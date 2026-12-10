"""Hybrid retrieval: keyword (BM25) + vector search, fused into one ranking.

Two fusion methods are implemented; `retrieval.fusion` picks one and the
eval decides (see DECISIONS.md):

"score" (default)
    Each candidate gets  vector_part + keyword_part + filter_part, where
      vector_part  = cosine similarity, min-max scaled over the candidates
      keyword_part = bm25_weight * confidence * (BM25 score / best BM25 score)
      confidence   = how far the best keyword match stands out from the 10th
    The confidence term is the point. When the question contains a rare,
    exact term ("gate code 4471"), one chunk stands far above the rest and
    keyword search should win. When the question is a paraphrase, keyword
    scores are flat (many chunks share a common word) and should barely
    count. Rank-based fusion cannot tell these apart; scores can.

"rrf"
    Reciprocal-rank fusion: sum of weight / (rrf_k + rank) over the ranked
    lists. The standard baseline; needs no score calibration.

Who/when filters parsed from the question (`retrieval.query_filters`):
    "off"   ignored
    "hard"  only chunks that match are searched
    "soft"  matching chunks are boosted, others still allowed
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from imrag.config import Config
from imrag.index.store import ChunkRow, Filter, IndexStore
from imrag.llm import Embedder
from imrag.llm.base import Vectors
from imrag.retrieval.query import ParsedQuery, parse_query

_CONFIDENCE_DEPTH = 10  # the best keyword score is compared with the score at this rank


@dataclass
class Hit:
    chunk: ChunkRow
    score: float
    ranks: dict[str, int] = field(default_factory=dict)  # rrf: 1-based rank in each list
    parts: dict[str, float] = field(default_factory=dict)  # score fusion: the components
    vector_score: float | None = None  # raw cosine similarity, when known


@dataclass
class SearchResult:
    question: str
    hits: list[Hit]
    parsed: ParsedQuery
    best_vector_score: float | None  # highest cosine similarity seen (abstention signal)
    keyword_matches: int  # how many chunks matched any keyword (capped at `candidates`)


@dataclass(frozen=True)
class RetrievalSettings:
    mode: str = "hybrid"  # hybrid | bm25 | vector
    fusion: str = "score"  # score | rrf
    top_k: int = 8
    candidates: int = 50
    bm25_weight: float = 1.0
    vector_weight: float = 1.0
    rrf_k: int = 60
    query_filters: str = "soft"  # off | hard | soft
    soft_filter_boost: float = 0.25  # score fusion: added to chunks that match the filter
    soft_unfiltered_weight: float = 0.5  # rrf: weight of the unfiltered lists in soft mode
    rerank: bool = False
    reranker: str = "listwise"  # listwise | decision
    rerank_candidates: int = 20

    @classmethod
    def from_config(cls, cfg: Config) -> RetrievalSettings:
        section = cfg.section("retrieval")
        filters = section.get("query_filters", "soft")
        if isinstance(filters, bool):  # tolerate true/false
            filters = "soft" if filters else "off"
        defaults = cls()
        return cls(
            mode=str(section.get("mode", defaults.mode)),
            fusion=str(section.get("fusion", defaults.fusion)),
            top_k=int(section.get("top_k", defaults.top_k)),
            candidates=int(section.get("candidates", defaults.candidates)),
            bm25_weight=float(section.get("bm25_weight", defaults.bm25_weight)),
            vector_weight=float(section.get("vector_weight", defaults.vector_weight)),
            rrf_k=int(section.get("rrf_k", defaults.rrf_k)),
            query_filters=str(filters),
            soft_filter_boost=float(section.get("soft_filter_boost", defaults.soft_filter_boost)),
            soft_unfiltered_weight=float(section.get("soft_unfiltered_weight", defaults.soft_unfiltered_weight)),
            rerank=bool(section.get("rerank", defaults.rerank)),
            reranker=str(section.get("reranker", defaults.reranker)),
            rerank_candidates=int(section.get("rerank_candidates", defaults.rerank_candidates)),
        )


def reciprocal_rank_fusion(
    ranked_lists: list[tuple[str, float, list[int]]], rrf_k: int
) -> list[tuple[int, float, dict[str, int]]]:
    """Fuse ranked id lists. Input: [(list_name, weight, [ids best-first])].

    Returns [(id, fused_score, {list_name: rank})], best first; ties keep
    first-seen order so results are deterministic.
    """
    scores: dict[int, float] = {}
    ranks: dict[int, dict[str, int]] = {}
    for name, weight, ids in ranked_lists:
        for rank, chunk_id in enumerate(ids, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + weight / (rrf_k + rank)
            ranks.setdefault(chunk_id, {})[name] = rank
    ordered = sorted(scores, key=lambda chunk_id: -scores[chunk_id])
    return [(chunk_id, scores[chunk_id], ranks[chunk_id]) for chunk_id in ordered]


def keyword_confidence(scores_best_first: list[float]) -> float:
    """How much the best keyword match stands out: 1.0 = alone at the top, 0.0 = flat.

    Compares the best score with the score at rank 10 (0 if there are fewer
    matches, so a term that matches only a handful of chunks counts as a
    confident hit).
    """
    if not scores_best_first or scores_best_first[0] <= 0:
        return 0.0
    best = scores_best_first[0]
    reference = scores_best_first[_CONFIDENCE_DEPTH - 1] if len(scores_best_first) >= _CONFIDENCE_DEPTH else 0.0
    return max(0.0, (best - reference) / best)


def score_fusion(
    vector: dict[int, float],
    keyword: dict[int, float],
    *,
    confidence: float,
    vector_weight: float,
    bm25_weight: float,
    boosted: set[int] | None = None,
    boost: float = 0.0,
) -> list[tuple[int, float, dict[str, float]]]:
    """Combine raw scores for a candidate set. Returns [(id, score, parts)], best first."""
    candidates = list(dict.fromkeys([*vector, *keyword]))
    low = min(vector.values(), default=0.0)
    span = max(vector.values(), default=0.0) - low
    best_keyword = max(keyword.values(), default=0.0)

    fused = []
    for chunk_id in candidates:
        parts = {
            "vector": vector_weight * ((vector[chunk_id] - low) / span if chunk_id in vector and span > 0 else 0.0),
            "bm25": bm25_weight * confidence * (keyword.get(chunk_id, 0.0) / best_keyword if best_keyword > 0 else 0.0),
            "filter": boost if boosted and chunk_id in boosted else 0.0,
        }
        fused.append((chunk_id, sum(parts.values()), parts))
    fused.sort(key=lambda item: -item[1])  # stable: ties keep candidate order
    return fused


class Retriever:
    def __init__(
        self,
        store: IndexStore,
        embedder: Embedder,
        app: sqlite3.Connection,
        settings: RetrievalSettings,
        reranker: Any | None = None,
    ) -> None:
        self.store = store
        self.embedder = embedder
        self.app = app
        self.settings = settings
        self.reranker = reranker

    def search(self, question: str, *, now: datetime | None = None, top_k: int | None = None) -> SearchResult:
        s = self.settings
        top_k = top_k or s.top_k
        parsed = (
            parse_query(question, self.app, now or datetime.now(_timezone(self.store)))
            if s.query_filters != "off" else ParsedQuery(question)
        )
        flt = parsed.filter if parsed.has_filter else None
        query_vector = self.embedder.embed_query(question) if s.mode in ("hybrid", "vector") else None

        # Candidate lists: unfiltered and/or filtered, from each enabled retriever.
        passes: list[tuple[str, Filter | None]]
        if flt is None:
            passes = [("", None)]
        elif s.query_filters == "hard":
            passes = [("", flt)]
        else:
            passes = [("filtered_", flt), ("", None)]
        keyword_lists: dict[str, list[tuple[int, float]]] = {}
        vector_lists: dict[str, list[tuple[int, float]]] = {}
        for prefix, pass_filter in passes:
            if s.mode in ("hybrid", "bm25"):
                keyword_lists[prefix] = self.store.search_keyword(question, s.candidates, pass_filter)
            if query_vector is not None:
                vector_lists[prefix] = self.store.search_vector(query_vector, s.candidates, pass_filter)

        if s.fusion == "rrf":
            fused = self._fuse_ranks(keyword_lists, vector_lists)
            vector_scores = {cid: score for rows in vector_lists.values() for cid, score in rows}
        else:
            fused, vector_scores = self._fuse_scores(question, query_vector, keyword_lists, vector_lists, flt)

        pool_size = max(top_k, s.rerank_candidates) if s.rerank and self.reranker else top_k
        pool = fused[:pool_size]
        chunks = self.store.get_chunks([chunk_id for chunk_id, _, _ in pool])
        hits = [
            Hit(
                chunk=chunks[chunk_id],
                score=score,
                ranks=detail if s.fusion == "rrf" else {},
                parts=detail if s.fusion != "rrf" else {},
                vector_score=vector_scores.get(chunk_id),
            )
            for chunk_id, score, detail in pool
        ]
        if s.rerank and self.reranker is not None and hits:
            hits = self.reranker.rerank(question, hits)
        return SearchResult(
            question=question,
            hits=hits[:top_k],
            parsed=parsed,
            best_vector_score=max(vector_scores.values()) if vector_scores else None,
            keyword_matches=max((len(rows) for rows in keyword_lists.values()), default=0),
        )

    def _fuse_ranks(
        self,
        keyword_lists: dict[str, list[tuple[int, float]]],
        vector_lists: dict[str, list[tuple[int, float]]],
    ) -> list[tuple[int, float, Any]]:
        s = self.settings
        soft = len(keyword_lists) > 1 or len(vector_lists) > 1
        ranked: list[tuple[str, float, list[int]]] = []
        for kind, lists, weight in (("bm25", keyword_lists, s.bm25_weight), ("vector", vector_lists, s.vector_weight)):
            for prefix, rows in lists.items():
                pass_weight = s.soft_unfiltered_weight if soft and prefix == "" else 1.0
                ranked.append((f"{prefix}{kind}", weight * pass_weight, [cid for cid, _ in rows]))
        return list(reciprocal_rank_fusion(ranked, s.rrf_k))

    def _fuse_scores(
        self,
        question: str,
        query_vector: Vectors | None,
        keyword_lists: dict[str, list[tuple[int, float]]],
        vector_lists: dict[str, list[tuple[int, float]]],
        flt: Filter | None,
    ) -> tuple[list[tuple[int, float, Any]], dict[int, float]]:
        s = self.settings
        candidates = list(dict.fromkeys(
            cid for lists in (vector_lists, keyword_lists) for rows in lists.values() for cid, _ in rows
        ))
        # Every candidate gets its true score from both retrievers, not just a rank in one list.
        vector = self.store.vector_scores(query_vector, candidates) if query_vector is not None else {}
        keyword = self.store.keyword_scores(question, candidates) if keyword_lists else {}

        # Confidence comes from the broadest keyword list (the one a hard filter restricts, if any).
        reference = keyword_lists.get("", next(iter(keyword_lists.values()), []))
        confidence = keyword_confidence([score for _, score in reference])
        if s.mode == "bm25":
            confidence = 1.0  # nothing to balance against

        boosted: set[int] | None = None
        if flt is not None and s.query_filters == "soft":
            boosted = {cid for prefix, rows in [*vector_lists.items(), *keyword_lists.items()]
                       if prefix == "filtered_" for cid, _ in rows}
            boosted |= self._matching(candidates, flt)
        fused = score_fusion(
            vector, keyword, confidence=confidence, vector_weight=s.vector_weight,
            bm25_weight=s.bm25_weight, boosted=boosted, boost=s.soft_filter_boost,
        )
        return list(fused), vector

    def _matching(self, chunk_ids: list[int], flt: Filter) -> set[int]:
        """Which of `chunk_ids` satisfy the who/when filter."""
        out = set()
        for chunk_id, chunk in self.store.get_chunks(chunk_ids).items():
            if flt.conv_ids is not None and chunk.conv_id not in flt.conv_ids:
                continue
            if flt.start_ts is not None and chunk.end_ts < flt.start_ts:
                continue
            if flt.end_ts is not None and chunk.start_ts > flt.end_ts:
                continue
            out.add(chunk_id)
        return out


def _timezone(store: IndexStore) -> ZoneInfo:
    """The timezone the index was chunked in (dates in questions are read in the same zone)."""
    return ZoneInfo(json.loads(store.manifest("chunk_settings") or "{}").get("timezone", "UTC"))
