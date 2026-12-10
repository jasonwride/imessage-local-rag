"""Named experiments: compare configurations on the dev split, one at a time.

An experiment is a list of (label, config overrides). Each variant gets its
own index (built on demand, cached on disk by index id) and is scored with
the same retrieval eval. The first variant is the baseline; every other
variant reports its change in recall@5 and MRR with a paired-bootstrap 95%
interval, so a difference that could be noise is visibly marked as such.

Variants run strictly one after another: the Mac and the GPU box cannot take
parallel model load. Experiments never touch the test split.
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from typing import Any

from imrag.config import Config
from imrag.eval.dataset import EvalItem
from imrag.eval.metrics import paired_bootstrap
from imrag.eval.run import run_retrieval_eval, trust_label
from imrag.index import build_index
from imrag.retrieval import RagEngine

Variant = tuple[str, dict[str, Any]]

EXPERIMENTS: dict[str, list[Variant]] = {
    # Step 4 asks for at least two chunking strategies; per_message is the "one embedding
    # per message" baseline the windows are meant to beat.
    "chunking": [
        ("gap_window 90m/1200c", {"chunking": {"strategy": "gap_window"}}),
        ("gap_window 30m/800c", {"chunking": {"strategy": "gap_window",
                                              "gap_window": {"gap_minutes": 30, "max_chars": 800}}}),
        ("gap_window 240m/2000c", {"chunking": {"strategy": "gap_window",
                                                "gap_window": {"gap_minutes": 240, "max_chars": 2000}}}),
        ("gap_window 90m/1200c, min session 300c", {"chunking": {"strategy": "gap_window",
                                                                 "gap_window": {"min_session_chars": 300}}}),
        ("turn_sliding 8/4", {"chunking": {"strategy": "turn_sliding"}}),
        ("turn_sliding 4/2", {"chunking": {"strategy": "turn_sliding",
                                           "turn_sliding": {"window_turns": 4, "stride_turns": 2}}}),
        ("per_message", {"chunking": {"strategy": "per_message"}}),
    ],
    # The three window settings worth a full re-embed of a large history.
    "chunking_short": [
        ("gap_window 90m/1200c", {"chunking": {"strategy": "gap_window"}}),
        ("gap_window 240m/2000c", {"chunking": {"strategy": "gap_window",
                                                "gap_window": {"gap_minutes": 240, "max_chars": 2000}}}),
        ("gap_window 90m/1200c, min session 300c", {"chunking": {"strategy": "gap_window",
                                                                 "gap_window": {"min_session_chars": 300}}}),
    ],
    # Smaller windows than the default (larger ones measured worse on real data).
    "chunking_small": [
        ("gap_window 90m/1200c", {"chunking": {"strategy": "gap_window"}}),
        ("gap_window 90m/800c", {"chunking": {"strategy": "gap_window", "gap_window": {"max_chars": 800}}}),
        ("gap_window 30m/800c", {"chunking": {"strategy": "gap_window",
                                              "gap_window": {"gap_minutes": 30, "max_chars": 800}}}),
        ("gap_window 90m/600c", {"chunking": {"strategy": "gap_window", "gap_window": {"max_chars": 600}}}),
    ],
    "rerank": [
        ("no rerank", {"retrieval": {"rerank": False}}),
        ("listwise, top 20", {"retrieval": {"rerank": True, "reranker": "listwise", "rerank_candidates": 20}}),
        ("decision model, top 20", {"retrieval": {"rerank": True, "reranker": "decision", "rerank_candidates": 20},
                                    "models": {"reranker": {"name": "d3:4b"}}}),
    ],
    "header": [
        ("header on", {}),
        ("header off", {"chunking": {"gap_window": {"header": False}}}),
        ("reactions off", {"chunking": {"reactions": False}}),
    ],
    "fusion": [
        ("score, bm25 1.0", {"retrieval": {"fusion": "score", "bm25_weight": 1.0}}),
        ("score, bm25 0.5", {"retrieval": {"fusion": "score", "bm25_weight": 0.5}}),
        ("score, bm25 1.5", {"retrieval": {"fusion": "score", "bm25_weight": 1.5}}),
        ("rrf, bm25 1.0, k 60", {"retrieval": {"fusion": "rrf", "bm25_weight": 1.0, "rrf_k": 60}}),
        ("rrf, bm25 0.3, k 10", {"retrieval": {"fusion": "rrf", "bm25_weight": 0.3, "rrf_k": 10}}),
        ("vector only", {"retrieval": {"mode": "vector"}}),
        ("bm25 only", {"retrieval": {"mode": "bm25"}}),
    ],
    # Two loose ends from the embedding comparison: the largest Qwen embedder, and
    # embeddinggemma-2 without the prefixes that were assumed for it.
    "embedding_extra": [
        ("bge-m3", {"models": {"embedding": {"name": "bge-m3"}}}),
        ("qwen3-embedding:8b", {"models": {"embedding": {"name": "qwen3-embedding:8b"}}}),
        ("embeddinggemma-2:570m, no prefixes", {"models": {"embedding": {
            "name": "embeddinggemma-2:570m", "query_prefix": "", "document_prefix": ""}}}),
    ],
    "fusion_weights": [
        ("score, bm25 1.0", {"retrieval": {"fusion": "score", "bm25_weight": 1.0}}),
        ("score, bm25 1.5", {"retrieval": {"fusion": "score", "bm25_weight": 1.5}}),
        ("score, bm25 2.0", {"retrieval": {"fusion": "score", "bm25_weight": 2.0}}),
        ("score, bm25 3.0", {"retrieval": {"fusion": "score", "bm25_weight": 3.0}}),
    ],
    # Photo captions in the window text (DECISIONS.md, photos). Run `imrag captions run`
    # first; add `--kind photo` to score only the questions whose answer is in a picture.
    "captions": [
        ("no captions", {"chunking": {"captions": False}}),
        ("captions", {"chunking": {"captions": True}}),
    ],
    # Which reading of a photo goes into the window (DECISIONS.md, media): the vision model's caption,
    # Apple Vision's text and labels, or both. Caption both ways first (`imrag captions run`,
    # once with `--set models.captioner.backend=apple --set models.captioner.name=apple-vision`).
    "photo_readers": [
        ("no captions", {"chunking": {"captions": False}}),
        ("vision model", {"chunking": {"captions": True}}),
        ("apple vision", {"chunking": {"captions": True},
                          "models": {"captioner": {"name": "apple-vision", "backend": "apple"}}}),
        ("both", {"chunking": {"captions": True}, "captions": {"also": ["apple-vision|v1"]}}),
    ],
    "filter_boost": [
        ("soft 0.25", {"retrieval": {"query_filters": "soft", "soft_filter_boost": 0.25}}),
        ("soft 0.1", {"retrieval": {"query_filters": "soft", "soft_filter_boost": 0.1}}),
        ("soft 0.5", {"retrieval": {"query_filters": "soft", "soft_filter_boost": 0.5}}),
        ("off", {"retrieval": {"query_filters": "off"}}),
        ("hard", {"retrieval": {"query_filters": "hard"}}),
    ],
}


def embedding_variants(models: Sequence[str]) -> list[Variant]:
    """One variant per embedding model name (prefixes come from [embedding_profiles])."""
    return [(name, {"models": {"embedding": {"name": name}}}) for name in models]


def _scores(records: list[dict[str, Any]]) -> tuple[list[float], list[float]]:
    hits = [1.0 if r["rank"] and r["rank"] <= 5 else 0.0 for r in records]
    reciprocal = [1.0 / r["rank"] if r["rank"] else 0.0 for r in records]
    return hits, reciprocal


def run_experiment(
    cfg: Config, name: str, variants: Sequence[Variant], items: Sequence[EvalItem]
) -> dict[str, Any]:
    """Build (if needed) and score each variant on `items`. Returns a report with a table."""
    ks = [int(k) for k in cfg.section("eval").get("ks", [1, 3, 5, 10])]
    rows: list[dict[str, Any]] = []
    baseline: tuple[list[float], list[float]] | None = None

    for label, overrides in variants:
        variant_cfg = cfg.with_overrides(overrides)
        build = build_index(variant_cfg)
        engine = RagEngine.open(variant_cfg)
        try:
            result = run_retrieval_eval(engine, items, ks)
        finally:
            engine.close()
        scores = _scores(result["records"])
        row: dict[str, Any] = {
            "variant": label,
            **result["metrics"],
            "chunks": build["chunks"],
            "embedded_now": build["embedded"],
            "embed_seconds": build["embed_seconds"],
            "ms_per_query": round(1000 * (result["seconds_per_question"] or 0), 1),
            "index_id": build["index_id"],
        }
        if baseline is None:
            baseline = scores
        else:
            for metric, base, variant in (("recall@5", baseline[0], scores[0]), ("mrr", baseline[1], scores[1])):
                delta, low, high = paired_bootstrap(base, variant)
                row[f"d_{metric}"] = round(delta, 4)
                row[f"d_{metric}_ci95"] = [round(low, 4), round(high, 4)]
                row[f"d_{metric}_significant"] = low > 0 or high < 0
        rows.append(row)

    report = {
        "experiment": name,
        "trust": trust_label(items, "dev"),
        "n_questions": rows[0]["n"] if rows else 0,
        "rows": rows,
        "table": format_table(rows, ks),
    }
    directory = cfg.paths.eval_dir / "experiments"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{time.strftime('%Y%m%d-%H%M%S')}_{name}.json"
    path.write_text(json.dumps(report, indent=2))
    report["saved_to"] = str(path)
    return report


def format_table(rows: Sequence[dict[str, Any]], ks: Sequence[int]) -> str:
    """Markdown table of the results (numbers only; safe to paste into DECISIONS.md)."""
    headers = ["variant", *[f"R@{k}" for k in ks], "MRR", "ΔR@5 (95% CI)", "ΔMRR (95% CI)", "chunks", "ms/q"]
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]

    def delta(row: dict[str, Any], metric: str) -> str:
        if f"d_{metric}" not in row:
            return "baseline"
        low, high = row[f"d_{metric}_ci95"]
        mark = "" if row[f"d_{metric}_significant"] else " (ns)"
        return f"{row[f'd_{metric}']:+.3f} [{low:+.3f}, {high:+.3f}]{mark}"

    for row in rows:
        cells = [
            row["variant"],
            *[f"{row[f'recall@{k}']:.3f}" for k in ks],
            f"{row['mrr']:.3f}",
            delta(row, "recall@5"),
            delta(row, "mrr"),
            str(row["chunks"]),
            str(row["ms_per_query"]),
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)
