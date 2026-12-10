"""Retrieval and answering: fusion, who/when parsing, filters, reranking, cited answers."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from imrag.config import Config
from imrag.db import open_app_db
from imrag.eval.dataset import eval_set_path, load_items
from imrag.llm import LLMError
from imrag.llm.fake import FakeGenerator, FakeScorer
from imrag.retrieval import NOT_FOUND_TEXT, RagEngine
from imrag.retrieval.answer import build_context
from imrag.retrieval.query import _mentions, parse_dates, parse_query
from imrag.retrieval.rerank import LLMReranker, ScoreReranker
from imrag.retrieval.search import keyword_confidence, reciprocal_rank_fusion, score_fusion

UTC = ZoneInfo("UTC")
NOW = datetime(2025, 11, 12, 15, 0, tzinfo=UTC)  # a Wednesday


def day(year: int, month: int, dom: int, *, end: bool = False) -> int:
    moment = datetime(year, month, dom, 23, 59, 59, tzinfo=UTC) if end else datetime(year, month, dom, tzinfo=UTC)
    return int(moment.timestamp())


# --- fusion -----------------------------------------------------------------------
def test_reciprocal_rank_fusion() -> None:
    fused = reciprocal_rank_fusion([("bm25", 1.0, [1, 2, 3]), ("vector", 1.0, [3, 1, 4])], rrf_k=60)
    order = [chunk_id for chunk_id, _, _ in fused]
    assert order == [1, 3, 2, 4]  # 1 and 3 appear in both lists; 1 has the better ranks
    by_id = {chunk_id: (score, ranks) for chunk_id, score, ranks in fused}
    assert by_id[1][0] == pytest.approx(1 / 61 + 1 / 62)
    assert by_id[1][1] == {"bm25": 1, "vector": 2}
    # A weight of zero removes a list's influence.
    only_bm25 = reciprocal_rank_fusion([("bm25", 1.0, [1, 2]), ("vector", 0.0, [2, 1])], rrf_k=60)
    assert [chunk_id for chunk_id, _, _ in only_bm25] == [1, 2]


def test_keyword_confidence_separates_exact_hits_from_flat_matches() -> None:
    assert keyword_confidence([]) == 0.0
    assert keyword_confidence([12.0]) == 1.0  # a term found in one chunk only
    assert keyword_confidence([12.0, 3.0, 2.0]) == 1.0  # fewer than ten matches: still a rare term
    flat = [5.0 - 0.05 * i for i in range(30)]
    peaked = [14.0, *[3.0 - 0.05 * i for i in range(29)]]
    assert keyword_confidence(flat) < 0.15
    assert keyword_confidence(peaked) > 0.75


def test_score_fusion_lets_a_confident_keyword_hit_win() -> None:
    vector = {1: 0.70, 2: 0.60, 3: 0.58, 4: 0.50}  # chunk 1 is semantically closest
    keyword = {3: 14.0, 2: 3.0}  # chunk 3 contains the exact term
    common = dict(vector_weight=1.0, bm25_weight=1.0)
    confident = score_fusion(vector, keyword, confidence=0.9, **common)
    assert [chunk_id for chunk_id, _, _ in confident] == [3, 1, 2, 4]
    unsure = score_fusion(vector, keyword, confidence=0.1, **common)
    assert [chunk_id for chunk_id, _, _ in unsure] == [1, 2, 3, 4]  # flat keyword scores barely count
    parts = {chunk_id: detail for chunk_id, _, detail in confident}
    assert parts[1] == {"vector": 1.0, "bm25": 0.0, "filter": 0.0}
    assert parts[3]["bm25"] == pytest.approx(0.9)
    # A soft who/when boost can lift a matching chunk past a slightly better one.
    boosted = score_fusion(vector, {}, confidence=0.0, boosted={2}, boost=0.6, **common)
    assert [chunk_id for chunk_id, _, _ in boosted][0] == 2
    assert score_fusion({}, {}, confidence=0.0, **common) == []


def test_rrf_fusion_is_still_available(indexed_cfg: Config) -> None:
    engine = RagEngine.open(indexed_cfg.with_overrides({"retrieval": {"fusion": "rrf"}}))
    hits = engine.search("Which restaurant did Maya and I settle on?").hits
    engine.close()
    assert hits and all(hit.ranks and not hit.parts for hit in hits)
    assert any(name.startswith("filtered_") for hit in hits for name in hit.ranks)


# --- dates ------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("question", "start", "end"),
    [
        ("what did we plan in March 2024?", day(2024, 3, 1), day(2024, 3, 31, end=True)),
        ("dinner on Sept 5, 2023", day(2023, 9, 5), day(2023, 9, 5, end=True)),
        ("what happened in 2022", day(2022, 1, 1), day(2022, 12, 31, end=True)),
        ("the movie in February", day(2025, 2, 1), day(2025, 2, 28, end=True)),  # most recent February
        ("the trip in December", day(2024, 12, 1), day(2024, 12, 31, end=True)),  # December 2025 is in the future
        ("what did she say yesterday", day(2025, 11, 11), day(2025, 11, 11, end=True)),
        ("plans from last week", day(2025, 11, 3), day(2025, 11, 9, end=True)),
        ("anything last month?", day(2025, 10, 1), day(2025, 10, 31, end=True)),
        ("what did we do last year", day(2024, 1, 1), day(2024, 12, 31, end=True)),
        ("last weekend", day(2025, 11, 8), day(2025, 11, 9, end=True)),
        ("on March 5th", day(2025, 3, 5), day(2025, 3, 5, end=True)),
    ],
)
def test_date_expressions(question: str, start: int, end: int) -> None:
    parsed = parse_dates(question, NOW)
    assert parsed is not None
    assert (parsed[0], parsed[1]) == (start, end)


def test_approximate_and_absent_dates() -> None:
    weeks = parse_dates("what did Sam say two weeks ago", NOW)
    assert weeks is not None
    assert weeks[0] <= day(2025, 10, 29) <= weeks[1]
    assert weeks[1] - weeks[0] < 10 * 86_400
    for question in ("what is the wifi password", "who is Maya's dentist", "may I ask what the plan is"):
        assert parse_dates(question, NOW) is None


def test_dates_use_the_given_timezone() -> None:
    denver = datetime(2025, 11, 12, 15, 0, tzinfo=ZoneInfo("America/Denver"))
    parsed = parse_dates("in March 2024", denver)
    assert parsed is not None
    assert parsed[0] == int(datetime(2024, 3, 1, tzinfo=ZoneInfo("America/Denver")).timestamp())


# --- people -----------------------------------------------------------------------
def test_name_matching_rules() -> None:
    assert _mentions("What did Maya say?", "Maya", first_name_only=True)
    assert not _mentions("what did maya say?", "Maya", first_name_only=True)  # bare first names need a capital
    assert _mentions("what did maya patel say?", "Maya Patel", first_name_only=False)
    assert not _mentions("Mayans built pyramids", "Maya", first_name_only=True)
    # Names that are also words: fine mid-sentence, ignored as the first word.
    assert _mentions("What did Will say about it?", "Will", first_name_only=True)
    assert not _mentions("Will the package arrive today?", "Will", first_name_only=True)
    assert not _mentions("when will it arrive", "Will", first_name_only=True)


def test_parse_query_finds_people_groups_and_dates(indexed_cfg: Config) -> None:
    app = open_app_db(indexed_cfg.paths.app_db)

    def convs(title: str) -> set[int]:
        return {row[0] for row in app.execute("SELECT conv_id FROM conversations WHERE title = ?", (title,))}

    maya = parse_query("Which restaurant did Maya and I settle on in March 2024?", app, NOW)
    assert maya.people == ("Maya Patel",)
    assert maya.conv_ids is not None and convs("Maya Patel") <= maya.conv_ids
    assert len(maya.conv_ids) == 2  # her direct chat and the unnamed group she is in
    assert (maya.start_ts, maya.end_ts) == (day(2024, 3, 1), day(2024, 3, 31, end=True))

    group = parse_query("What are the dates of the Lisbon trip planned in the Trip Crew group chat?", app, NOW)
    assert group.conv_ids == frozenset(convs("Trip Crew"))

    nobody = parse_query("what is the gate code", app, NOW)
    assert not nobody.has_filter and nobody.conv_ids is None
    app.close()


# --- search on the indexed fixture ------------------------------------------------
def recall_at(engine: RagEngine, items: list[Any], k: int) -> float:
    hits = 0
    for item in items:
        result = engine.search(item.question, top_k=k)
        members = engine.store.chunk_messages([hit.chunk.chunk_id for hit in result.hits])
        found = {guid for hit in result.hits for _, guid in members[hit.chunk.chunk_id]}
        hits += bool(found & set(item.evidence_guids))
    return hits / len(items)


def test_hybrid_search_finds_the_evidence(indexed_cfg: Config) -> None:
    items = [i for i in load_items(eval_set_path(indexed_cfg)) if i.answerable][:60]
    recalls = {}
    for mode in ("hybrid", "bm25", "vector"):
        engine = RagEngine.open(indexed_cfg.with_overrides({"retrieval": {"mode": mode}}))
        recalls[mode] = recall_at(engine, items, 10)
        hits = engine.search(items[0].question).hits
        engine.close()
        if mode == "bm25":
            assert all(hit.parts["vector"] == 0 and hit.vector_score is None for hit in hits)
        if mode == "vector":
            assert all(hit.parts["bm25"] == 0 for hit in hits)
    # The questions are deliberately paraphrased, and the test embedder is only a bag of
    # words, so this checks that the plumbing works, not retrieval quality. Quality is
    # measured with real models by `imrag eval` (see DECISIONS.md).
    assert all(recall >= 0.4 for recall in recalls.values()), recalls
    assert recalls["hybrid"] >= min(recalls["bm25"], recalls["vector"]), recalls


def test_filter_modes(indexed_cfg: Config) -> None:
    question = "Which restaurant did Maya and I settle on?"
    app = open_app_db(indexed_cfg.paths.app_db)
    maya_convs = parse_query(question, app, NOW).conv_ids
    app.close()
    assert maya_convs

    def conv_ids(mode: str) -> list[int]:
        engine = RagEngine.open(indexed_cfg.with_overrides({"retrieval": {"query_filters": mode}}))
        result = engine.search(question, top_k=8)
        engine.close()
        if mode == "off":
            assert not result.parsed.has_filter
        return [hit.chunk.conv_id for hit in result.hits]

    assert set(conv_ids("hard")) <= maya_convs  # hard: nothing outside her conversations
    soft, off = conv_ids("soft"), conv_ids("off")
    in_scope = lambda ids: sum(1 for conv_id in ids if conv_id in maya_convs)  # noqa: E731
    assert in_scope(soft) >= in_scope(off)  # soft: her conversations are boosted, others still allowed


# --- reranking --------------------------------------------------------------------
def test_reranker_reorders_and_survives_bad_output(indexed_cfg: Config) -> None:
    engine = RagEngine.open(indexed_cfg)
    hits = engine.search("dinner plans", top_k=5).hits
    engine.close()
    spec = indexed_cfg.model("reranker")

    reordered = LLMReranker(FakeGenerator(spec, lambda *_: '{"ranking": [3, 1, 99, 3]}')).rerank("q", hits)
    assert [h.chunk.chunk_id for h in reordered] == [hits[i].chunk.chunk_id for i in (2, 0, 1, 3, 4)]

    for reply in ("not json", '{"ranking": "nope"}', "{}"):
        same = LLMReranker(FakeGenerator(spec, lambda *_, r=reply: r)).rerank("q", hits)
        assert [h.chunk.chunk_id for h in same] == [h.chunk.chunk_id for h in hits]

    def unavailable(*_: Any) -> str:
        raise LLMError("down")

    assert LLMReranker(FakeGenerator(spec, unavailable)).rerank("q", hits) == hits


def test_rerank_setting_wires_the_reranker_in(indexed_cfg: Config) -> None:
    cfg = indexed_cfg.with_overrides({"retrieval": {"rerank": True, "rerank_candidates": 6}})
    seen: list[str] = []

    def reverse(prompt: str, system: str | None, schema: Any) -> str:
        seen.append(prompt)
        return json.dumps({"ranking": [6, 5, 4, 3, 2, 1]})

    plain = RagEngine.open(indexed_cfg)
    baseline = [h.chunk.chunk_id for h in plain.search("dinner plans with Maya", top_k=6).hits]
    plain.close()
    engine = RagEngine.open(cfg, reranker=FakeGenerator(cfg.model("reranker"), reverse))
    reranked = [h.chunk.chunk_id for h in engine.search("dinner plans with Maya", top_k=3).hits]
    engine.close()
    assert len(seen) == 1 and reranked == baseline[::-1][:3]


def test_score_reranker_orders_by_probability(indexed_cfg: Config) -> None:
    engine = RagEngine.open(indexed_cfg)
    hits = engine.search("gate code stairs floor", top_k=6).hits
    engine.close()
    scorer = FakeScorer(indexed_cfg.model("reranker"))
    reranked = ScoreReranker(scorer).rerank("gate code stairs floor", list(hits))
    scores = [hit.parts["rerank"] for hit in reranked]
    assert scores == sorted(scores, reverse=True) and scorer.calls == 6
    assert {h.chunk.chunk_id for h in reranked} == {h.chunk.chunk_id for h in hits}

    class Down(FakeScorer):
        def score(self, question: str, passages: Any) -> list[float]:
            raise LLMError("down")

    assert ScoreReranker(Down(indexed_cfg.model("reranker"))).rerank("q", hits) == hits


def test_decision_reranker_can_be_selected_in_config(indexed_cfg: Config) -> None:
    cfg = indexed_cfg.with_overrides({"retrieval": {"rerank": True, "reranker": "decision", "rerank_candidates": 12}})
    engine = RagEngine.open(cfg)
    hits = engine.search("gate code stairs floor", top_k=4).hits
    engine.close()
    assert len(hits) == 4 and all("rerank" in hit.parts for hit in hits)
    off = RagEngine.open(indexed_cfg)
    assert all("rerank" not in hit.parts for hit in off.search("gate code stairs floor", top_k=4).hits)
    off.close()


# --- answering --------------------------------------------------------------------
def answering_engine(cfg: Config, reply: Any) -> tuple[RagEngine, FakeGenerator]:
    generator = FakeGenerator(
        cfg.model("answer"), lambda *_: reply if isinstance(reply, str) else json.dumps(reply)
    )
    return RagEngine.open(cfg, answerer=generator), generator


def test_answer_cites_real_messages_and_drops_invented_citations(indexed_cfg: Config) -> None:
    item = next(i for i in load_items(eval_set_path(indexed_cfg)) if i.answerable)
    engine, generator = answering_engine(
        indexed_cfg, {"found": True, "answer": "It was agreed.", "citations": [2, 999, 2, "x", 1]}
    )
    answer = engine.ask(item.question, now=NOW)
    engine.close()

    assert answer.status == "answered" and answer.text == "It was agreed."
    assert len(answer.citations) == 2  # 999 and "x" are not in the context; the duplicate is merged
    for citation in answer.citations:
        assert citation.guid and citation.when and citation.sender and citation.conversation and citation.text
    assert [c.ts for c in answer.citations] == sorted(c.ts for c in answer.citations)

    prompt = generator.prompts[0]
    assert item.question in prompt and "Today is Wednesday, November 12, 2025" in prompt
    assert "[1] " in prompt and "--- " in prompt  # numbered messages under dated excerpt headers


@pytest.mark.parametrize("reply", [
    {"found": False, "answer": "maybe 7pm?", "citations": [1]},
    {"found": True, "answer": "  ", "citations": [1]},
])
def test_not_found_instead_of_a_guess(indexed_cfg: Config, reply: dict[str, Any]) -> None:
    engine, _ = answering_engine(indexed_cfg, reply)
    answer = engine.ask("What is Jordan allergic to?", now=NOW)
    engine.close()
    assert answer.status == "not_found" and not answer.found
    assert answer.text == NOT_FOUND_TEXT and answer.citations == []


def test_answer_without_valid_citation_is_flagged(indexed_cfg: Config) -> None:
    engine, _ = answering_engine(indexed_cfg, {"found": True, "answer": "Thursday.", "citations": [4242]})
    answer = engine.ask("When is dinner with Maya?", now=NOW)
    engine.close()
    assert answer.status == "answered_uncited" and answer.citations == []


def test_no_retrieval_means_no_model_call(indexed_cfg: Config) -> None:
    cfg = indexed_cfg.with_overrides({"retrieval": {"mode": "bm25", "query_filters": "off"}})
    engine, generator = answering_engine(cfg, {"found": True, "answer": "x", "citations": [1]})
    answer = engine.ask("zzzqqq xyzzy plugh", now=NOW)  # matches no keyword at all
    engine.close()
    assert answer.status == "not_found" and generator.prompts == []


def test_low_similarity_gate_abstains_without_calling_the_model(indexed_cfg: Config) -> None:
    cfg = indexed_cfg.with_overrides({"retrieval": {"min_vector_score": 0.99, "query_filters": "off"}})
    engine, generator = answering_engine(cfg, {"found": True, "answer": "x", "citations": [1]})
    assert engine.ask("zzzqqq xyzzy plugh", now=NOW).status == "not_found"
    assert generator.prompts == []
    # A question with keyword matches still goes to the model.
    assert engine.ask("dinner restaurant", now=NOW).found
    engine.close()


def test_model_errors_propagate(indexed_cfg: Config) -> None:
    engine, _ = answering_engine(indexed_cfg, "this is not json")
    with pytest.raises(LLMError):
        engine.ask("When is dinner with Maya?", now=NOW)
    engine.close()


def test_context_merges_overlapping_chunks_and_respects_the_budget(indexed_cfg: Config) -> None:
    engine = RagEngine.open(indexed_cfg)
    hits = engine.search("dinner plans with Maya", top_k=8).hits

    context, numbered = build_context(engine.app, engine.store, hits, tz=engine.tz, my_name="Me", max_chars=10**6)
    ids = [message.msg_id for message in numbered.values()]
    assert len(ids) == len(set(ids))  # a message shared by two chunks appears once
    assert list(numbered) == list(range(1, len(numbered) + 1))
    members = engine.store.chunk_messages([h.chunk.chunk_id for h in hits])
    assert set(ids) <= {msg_id for rows in members.values() for msg_id, _ in rows}
    assert context.count("--- ") >= 1

    _, small = build_context(engine.app, engine.store, hits, tz=engine.tz, my_name="Me", max_chars=200)
    assert 0 < len(small) < len(numbered)  # only the best chunk fits, and it is always included
    assert build_context(engine.app, engine.store, [], tz=engine.tz, my_name="Me", max_chars=100) == ("", {})
    engine.close()
