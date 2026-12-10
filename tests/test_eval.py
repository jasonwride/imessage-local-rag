"""Eval harness: metrics, dataset rules, proposing, labeling, runs and experiments."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from imrag.config import Config
from imrag.eval.dataset import EvalItem, eval_set_path, load_items, save_items, select, split_for
from imrag.eval.experiments import EXPERIMENTS, embedding_variants, run_experiment
from imrag.eval.label import add_question, label_candidates
from imrag.eval.metrics import (
    bootstrap_ci,
    contains_all,
    first_hit_rank,
    mean_reciprocal_rank,
    paired_bootstrap,
    recall_at_k,
)
from imrag.eval.propose import is_grounded, propose_candidates
from imrag.eval.run import run_answer_eval, run_eval, run_retrieval_eval
from imrag.llm.fake import FakeGenerator
from imrag.retrieval import RagEngine


# --- metrics ----------------------------------------------------------------------
def test_rank_recall_and_mrr() -> None:
    retrieved = [{"a", "b"}, {"c"}, {"d", "e"}]
    assert first_hit_rank(retrieved, {"c", "zzz"}) == 2
    assert first_hit_rank(retrieved, {"zzz"}) is None
    ranks = [1, 3, None, 10]
    assert recall_at_k(ranks, 1) == 0.25
    assert recall_at_k(ranks, 5) == 0.5
    assert recall_at_k(ranks, 10) == 0.75
    assert mean_reciprocal_rank(ranks) == pytest.approx((1 + 1 / 3 + 0 + 0.1) / 4)
    assert recall_at_k([], 5) == 0.0 and mean_reciprocal_rank([]) == 0.0


def test_must_include_matching_is_forgiving_about_formatting() -> None:
    assert contains_all("Dinner was set for 7:30 PM at Luigi's.", ["7:30", "luigi's"])
    assert contains_all("The trip runs June 12–16, 2025.", ["june 12-16"])  # en dash vs hyphen
    assert contains_all("It cost $1,250 with labor", ["1250"])
    assert not contains_all("Dinner was at 8:00", ["7:30"])
    assert contains_all("anything", [])


def test_bootstrap_intervals() -> None:
    low, high = bootstrap_ci([1.0] * 50 + [0.0] * 50)
    assert 0.35 < low < 0.5 < high < 0.65
    # A consistent improvement is significant; pure noise is not.
    base = [0.0, 1.0] * 50
    delta, low, high = paired_bootstrap(base, [min(1.0, b + 0.5) for b in base])
    assert delta == pytest.approx(0.25) and low > 0
    delta, low, high = paired_bootstrap(base, base[::-1])
    assert low < 0 < high
    with pytest.raises(ValueError, match="same questions"):
        paired_bootstrap([1.0], [1.0, 0.0])


# --- dataset ----------------------------------------------------------------------
def test_split_is_deterministic_and_close_to_the_target() -> None:
    groups = [f"conv{i}:day{i * 7}" for i in range(2000)]
    splits = [split_for(group, 0.3) for group in groups]
    assert splits == [split_for(group, 0.3) for group in groups]
    assert 0.26 < splits.count("test") / len(splits) < 0.34


def test_only_approved_questions_are_used_unless_asked(tmp_path: Any) -> None:
    items = [
        EvalItem("q1", "?", "a", ["g1"], status="approved", split="dev"),
        EvalItem("q2", "?", "a", ["g2"], status="candidate", split="dev"),
        EvalItem("q3", "?", "a", ["g3"], status="rejected", split="dev"),
        EvalItem("q4", "?", "a", ["g4"], status="approved", split="test"),
    ]
    path = tmp_path / "eval" / "questions.jsonl"
    save_items(path, items)
    loaded = load_items(path)
    assert loaded == items
    assert [i.qid for i in select(loaded, "dev")] == ["q1"]
    assert [i.qid for i in select(loaded, "dev", include_candidates=True)] == ["q1", "q2"]
    assert [i.qid for i in select(loaded, "test")] == ["q4"]
    assert [i.qid for i in select(loaded, "all")] == ["q1", "q4"]


def test_fixture_questions_are_split_by_fact(indexed_cfg: Config) -> None:
    items = load_items(eval_set_path(indexed_cfg))
    by_group: dict[str, set[str]] = {}
    for item in items:
        by_group.setdefault(item.group, set()).add(item.split)
    assert all(len(splits) == 1 for splits in by_group.values())  # no fact straddles dev and test
    share = sum(1 for i in items if i.split == "test") / len(items)
    assert 0.2 < share < 0.4


# --- retrieval eval ---------------------------------------------------------------
def test_retrieval_eval_reports_numbers_only(indexed_cfg: Config) -> None:
    items = select(load_items(eval_set_path(indexed_cfg)), "dev")[:40]
    engine = RagEngine.open(indexed_cfg)
    report = run_retrieval_eval(engine, items, [1, 3, 5, 10])
    engine.close()

    metrics = report["metrics"]
    answerable = [i for i in items if i.answerable]
    assert metrics["n"] == len(answerable)
    assert 0 <= metrics["recall@1"] <= metrics["recall@3"] <= metrics["recall@5"] <= metrics["recall@10"] <= 1
    assert metrics["recall@1"] <= metrics["mrr"] <= metrics["recall@10"]
    assert metrics["recall@5_ci95"][0] <= metrics["recall@5"] <= metrics["recall@5_ci95"][1]
    assert sum(kind["n"] for kind in report["by_kind"].values()) == metrics["n"]

    blob = json.dumps(report)
    assert not any(item.question in blob or (item.answer and f'"{item.answer}"' in blob) for item in items)
    assert set(report["records"][0]) == {"qid", "kind", "rank", "best_vector_score"}


# --- answer eval ------------------------------------------------------------------
def echo_context(prompt: str, system: str | None, schema: Any) -> str:
    """A 'model' that answers with the whole excerpt and cites every message."""
    numbers = [int(n) for n in re.findall(r"^\[(\d+)\] ", prompt, flags=re.MULTILINE)]
    excerpt = prompt.split("Question:")[0]
    return json.dumps({"found": True, "answer": excerpt, "citations": numbers})


def test_answer_eval_scores_correctness_citations_and_abstention(indexed_cfg: Config) -> None:
    all_items = select(load_items(eval_set_path(indexed_cfg)), "dev")
    items = [i for i in all_items if i.answerable][:15] + [i for i in all_items if not i.answerable][:5]
    spec = indexed_cfg.model("answer")

    engine = RagEngine.open(indexed_cfg, answerer=FakeGenerator(spec, echo_context))
    retrieval = run_retrieval_eval(engine, items, [8])
    echo = run_answer_eval(engine, items)["metrics"]
    engine.close()
    # Echoing the context is correct exactly when the evidence was retrieved...
    assert echo["answer_accuracy"] == pytest.approx(retrieval["metrics"]["recall@8"], abs=0.21)
    assert echo["cited_evidence_rate"] == pytest.approx(echo["answer_accuracy"], abs=0.21)
    assert echo["citation_precision"] < 0.5  # ...and citing everything is imprecise
    assert echo["abstention_accuracy"] == 0.0  # it never says "not found"
    assert echo["false_abstention_rate"] == 0.0

    never = FakeGenerator(spec, lambda *_: '{"found": false, "answer": "", "citations": []}')
    engine = RagEngine.open(indexed_cfg, answerer=never)
    silent = run_answer_eval(engine, items)
    engine.close()
    assert silent["metrics"]["answer_accuracy"] == 0.0
    assert silent["metrics"]["false_abstention_rate"] == 1.0
    assert silent["metrics"]["abstention_accuracy"] == 1.0
    assert silent["metrics"]["n_answerable"] == 15 and silent["metrics"]["n_unanswerable"] == 5


def test_questions_without_key_phrases_are_graded_by_the_judge(indexed_cfg: Config) -> None:
    item = next(i for i in load_items(eval_set_path(indexed_cfg)) if i.answerable)
    item.must_include = []
    engine = RagEngine.open(indexed_cfg, answerer=FakeGenerator(indexed_cfg.model("answer"), echo_context))
    judge_spec = indexed_cfg.model("judge")

    ungraded = run_answer_eval(engine, [item])
    assert ungraded["metrics"]["ungraded"] == 1 and ungraded["metrics"]["answer_accuracy"] == 0.0
    for verdict, expected in (("correct", 1.0), ("incorrect", 0.0)):
        judge = FakeGenerator(judge_spec, lambda *_, v=verdict: json.dumps({"verdict": v}))
        graded = run_answer_eval(engine, [item], judge=judge)
        assert graded["metrics"]["answer_accuracy"] == expected
        assert item.answer in judge.prompts[0]
    engine.close()


def test_run_eval_saves_a_report_and_logs_test_set_use(indexed_cfg: Config) -> None:
    items = load_items(eval_set_path(indexed_cfg))
    engine = RagEngine.open(indexed_cfg)
    dev = run_eval(indexed_cfg, engine, select(items, "dev")[:10], split="dev", name="unit dev")
    log_path = indexed_cfg.paths.eval_dir / "test_set_uses.log"
    assert not log_path.exists()
    assert dev["trust"] == "SYNTHETIC fixture"
    assert json.loads(Path(dev["saved_to"]).read_text())["retrieval"]["metrics"] == dev["retrieval"]["metrics"]

    run_eval(indexed_cfg, engine, select(items, "test")[:10], split="test", name="final check")
    assert "final check" in log_path.read_text()

    candidates = [EvalItem("c1", "anything about dinner?", "x", ["nope"], status="candidate")]
    assert "PROVISIONAL" in run_eval(indexed_cfg, engine, candidates, split="dev", name="p")["trust"]
    engine.close()


# --- proposing --------------------------------------------------------------------
def scripted_proposer(prompt: str, system: str | None, schema: Any) -> str:
    """Proposes: one grounded pair, one ungrounded, one with bad evidence."""
    first = re.search(r"^\[1\] \S+ \S+ [^:]+: (.+)$", prompt, flags=re.MULTILINE)
    assert first is not None
    word = max(re.findall(r"[a-z0-9']+", first.group(1).lower()), key=len)
    return json.dumps({"pairs": [
        {"question": f"What was said about {word} #{len(prompt)}?", "answer": word, "evidence": [1]},
        {"question": "What colour was the spaceship?", "answer": "ultramarine", "evidence": [1]},
        {"question": "Unsupported?", "answer": word, "evidence": [987]},
    ]})


def test_proposals_become_grounded_candidates(indexed_cfg: Config) -> None:
    path = eval_set_path(indexed_cfg)
    before = load_items(path)
    engine = RagEngine.open(indexed_cfg)
    generator = FakeGenerator(indexed_cfg.model("proposer"), scripted_proposer)
    stats = propose_candidates(indexed_cfg, engine, generator, n_chunks=6, per_chunk=3, seed=1)

    assert stats.chunks_sampled == 6 and stats.proposed == 18
    assert stats.kept == 6 and stats.dropped_ungrounded == 6 and stats.dropped_bad_evidence == 6
    new = load_items(path)[len(before):]
    assert len(new) == 6
    for item in new:
        assert item.status == "candidate" and item.source == "proposed" and item.split in ("dev", "test")
        assert len(item.evidence_guids) == 1 and item.qid.startswith("real-")
        assert engine.app.execute("SELECT 1 FROM messages WHERE guid = ?", (item.evidence_guids[0],)).fetchone()
    # Candidates are not part of the eval set until approved.
    assert len(select(load_items(path), "all")) == len(select(before, "all"))

    # A second round samples different conversation-days.
    again = propose_candidates(indexed_cfg, engine, generator, n_chunks=6, per_chunk=3, seed=1)
    groups = [item.group for item in load_items(path)[len(before):]]
    assert again.kept == 6 and len(set(groups)) == 12
    engine.close()


def test_who_and_when_answers_are_grounded_in_sender_and_date(indexed_cfg: Config) -> None:
    from imrag.eval.propose import evidence_text
    from imrag.retrieval import Hit
    from imrag.retrieval.answer import build_context

    engine = RagEngine.open(indexed_cfg)
    hit = engine.search("dinner with Maya", top_k=1).hits[0]
    _, numbered = build_context(engine.app, engine.store, [Hit(hit.chunk, 1.0)], tz=engine.tz, my_name="Me",
                                max_chars=10**6)
    message = next(m for m in numbered.values() if m.sender != "Me")
    text = evidence_text([message], engine.tz)
    engine.close()
    from datetime import datetime
    moment = datetime.fromtimestamp(message.ts, engine.tz)
    assert is_grounded(message.sender, text)  # "who said it?"
    assert is_grounded(moment.strftime("%B %-d, %Y"), text)  # "when?"
    assert is_grounded(moment.strftime("%B %Y"), text)
    assert not is_grounded("ultramarine spaceship", text)


def test_grounding_check() -> None:
    assert is_grounded("7:30", "ooh yes. 7:30?")
    assert is_grounded("Luigi's", "luigi's? havent been in forever")
    assert is_grounded("$42", "$42")
    assert not is_grounded("ultramarine", "dinner at seven")
    assert not is_grounded("the", "the plan is the plan")  # stopwords alone do not count


# --- labeling ---------------------------------------------------------------------
def test_label_cli_approves_edits_rejects_and_resumes(indexed_cfg: Config) -> None:
    path = eval_set_path(indexed_cfg)
    engine = RagEngine.open(indexed_cfg)
    generator = FakeGenerator(indexed_cfg.model("proposer"), scripted_proposer)
    propose_candidates(indexed_cfg, engine, generator, n_chunks=4, per_chunk=1, seed=3)
    candidates = [i for i in load_items(path) if i.status == "candidate"]
    assert len(candidates) == 4

    shown: list[str] = []
    answers = iter(["e", "A better question?", "w", "better answer", "k", "seven, luigi", "a",  # 1: edit, approve
                    "r",  # 2: reject
                    "x", "s",  # 3: unknown key is ignored, then skip
                    "q"])  # 4: quit
    counts = label_candidates(path, engine, input_fn=lambda _: next(answers), print_fn=shown.append)
    assert counts == {"approved": 1, "rejected": 1, "skipped": 1, "remaining": 2}

    by_id = {i.qid: i for i in load_items(path)}
    first = by_id[candidates[0].qid]
    assert (first.status, first.question, first.answer) == ("approved", "A better question?", "better answer")
    assert first.must_include == ["seven", "luigi"]
    assert by_id[candidates[1].qid].status == "rejected"
    assert by_id[candidates[2].qid].status == by_id[candidates[3].qid].status == "candidate"
    assert any(line.lstrip().startswith(">") for line in shown)  # evidence messages are marked

    # Resuming shows only what is still unreviewed.
    counts = label_candidates(path, engine, input_fn=lambda _: "a", print_fn=lambda _: None)
    assert counts == {"approved": 2, "rejected": 0, "skipped": 0, "remaining": 0}
    engine.close()


def test_add_your_own_question(indexed_cfg: Config) -> None:
    path = eval_set_path(indexed_cfg)
    engine = RagEngine.open(indexed_cfg)
    answers = iter(["Where did Maya and I eat?", "1", "Luigi's"])
    item = add_question(path, engine, test_fraction=0.3, input_fn=lambda _: next(answers), print_fn=lambda _: None)
    assert item is not None and item.answerable and item.evidence_guids and item.status == "approved"

    answers = iter(["What is my blood type?", "0"])
    none = add_question(path, engine, test_fraction=0.3, input_fn=lambda _: next(answers), print_fn=lambda _: None)
    assert none is not None and not none.answerable and none.kind == "unanswerable" and none.evidence_guids == []

    answers = iter(["Something?", ""])
    assert add_question(path, engine, test_fraction=0.3, input_fn=lambda _: next(answers), print_fn=lambda _: None) is None
    saved = {i.qid for i in load_items(path)}
    assert {item.qid, none.qid} <= saved
    engine.close()


# --- experiments ------------------------------------------------------------------
def test_experiment_compares_variants_with_their_own_indexes(indexed_cfg: Config) -> None:
    items = select(load_items(eval_set_path(indexed_cfg)), "dev")[:40]
    per_message = next(v for v in EXPERIMENTS["chunking"] if v[0] == "per_message")
    variants = [EXPERIMENTS["chunking"][0], per_message, *embedding_variants(["fake-two"])]
    report = run_experiment(indexed_cfg, "unit", variants, items)

    rows = report["rows"]
    assert [row["variant"] for row in rows] == ["gap_window 90m/1200c", "per_message", "fake-two"]
    assert len({row["index_id"] for row in rows}) == 3
    assert rows[1]["chunks"] > rows[0]["chunks"]  # one chunk per message is many more chunks
    assert "d_recall@5" not in rows[0] and "d_recall@5_ci95" in rows[1] and "d_mrr_significant" in rows[2]
    assert rows[0]["embedded_now"] == 0  # the baseline index already existed

    table = report["table"]
    assert table.count("\n") == 4 and "baseline" in table and "| per_message |" in table
    assert report["trust"] == "SYNTHETIC fixture"
    assert not any(item.question in json.dumps(report) for item in items)
    assert json.loads(Path(report["saved_to"]).read_text())["experiment"] == "unit"


# --- local second opinion ---------------------------------------------------------
def scripted_reviewer(prompt: str, system: str | None, schema: Any) -> str:
    """Answers every question; fails the checklist for questions that mention 'vague'."""
    if "Proposed answer:" not in prompt:  # step 1: answer independently
        assert ">" not in "".join(line[:4] for line in prompt.splitlines())  # evidence is not marked yet
        return json.dumps({"found": "unanswerable" not in prompt, "answer": "same thing"})
    vague = "vague" in prompt.split("Question:")[1].splitlines()[0]
    return json.dumps({"specific": not vague, "worth_asking": True, "supported": True, "same_fact": True})


def test_reviewer_passes_and_fails_candidates_without_touching_the_labels(indexed_cfg: Config) -> None:
    from imrag.eval.dataset import attach_reviews, load_reviews, reviews_path
    from imrag.eval.review import review_candidates
    from imrag.eval.run import trust_label

    path = eval_set_path(indexed_cfg)
    engine = RagEngine.open(indexed_cfg)
    propose_candidates(indexed_cfg, engine, FakeGenerator(indexed_cfg.model("proposer"), scripted_proposer),
                       n_chunks=3, per_chunk=1, seed=5)
    items = load_items(path)
    candidates = [i for i in items if i.status == "candidate"]
    assert len(candidates) == 3
    candidates[1].question = "A vague one?"
    candidates[2].question = "An unanswerable one?"
    save_items(path, items)
    labels_before = path.read_text()

    reviewer = FakeGenerator(indexed_cfg.model("reviewer"), scripted_reviewer)
    stats = review_candidates(indexed_cfg, engine, reviewer)
    assert (stats.reviewed, stats.passed, stats.failed) == (3, 1, 2)
    assert stats.reasons == {"vague": 1, "not_found": 1}
    assert path.read_text() == labels_before  # verdicts go to their own file

    # Already-reviewed questions are skipped on the next run.
    assert review_candidates(indexed_cfg, engine, reviewer).already_reviewed == 3

    items = load_items(path)
    attach_reviews(items, load_reviews(reviews_path(indexed_cfg)))
    passed = select(items, "all", auto_reviewed=True)
    assert candidates[0].qid in {i.qid for i in passed}
    assert not {candidates[1].qid, candidates[2].qid} & {i.qid for i in passed}
    assert "AUTO-REVIEWED" in trust_label([i for i in passed if i.status == "candidate"], "dev")

    # Saving (as a labeling session does) never writes verdicts into questions.jsonl ...
    save_items(path, items)
    assert '"review"' not in path.read_text()
    # ... and editing a question makes its old verdict stop applying.
    items[[i.qid for i in items].index(candidates[0].qid)].question = "Edited while labeling?"
    attach_reviews(items, load_reviews(reviews_path(indexed_cfg)))
    assert candidates[0].qid not in {i.qid for i in select(items, "all", auto_reviewed=True)}
    engine.close()


def test_reviewer_can_check_labeled_questions_for_agreement(indexed_cfg: Config) -> None:
    from imrag.eval.dataset import attach_reviews, describe, load_reviews, reviews_path
    from imrag.eval.review import review_candidates

    path = eval_set_path(indexed_cfg)
    engine = RagEngine.open(indexed_cfg)
    propose_candidates(indexed_cfg, engine, FakeGenerator(indexed_cfg.model("proposer"), scripted_proposer),
                       n_chunks=3, per_chunk=1, seed=5)
    items = load_items(path)
    mine = [i for i in items if i.status == "candidate"]
    assert len(mine) == 3
    mine[2].status = "rejected"  # three labeled, none left as candidates
    mine[0].status, mine[1].status = "approved", "rejected"
    save_items(path, items)

    reviewer = FakeGenerator(indexed_cfg.model("reviewer"), scripted_reviewer)
    assert review_candidates(indexed_cfg, engine, reviewer).reviewed == 0  # labeled ones are left alone
    assert review_candidates(indexed_cfg, engine, reviewer, labeled=True).reviewed == 3

    items = load_items(path)
    attach_reviews(items, load_reviews(reviews_path(indexed_cfg)))
    assert describe(items)["reviewer_vs_jason"] == {"jason approved, reviewer pass": 1, "jason rejected, reviewer pass": 2}
    engine.close()


# --- the jury ---------------------------------------------------------------------
def _as_candidates(cfg: Config, n: int) -> list[EvalItem]:
    """Copies of synthetic questions with text evidence, added to the eval set as drafted candidates."""
    from dataclasses import replace

    path = eval_set_path(cfg)
    items = load_items(path)
    good = [i for i in items if i.answerable and i.evidence_guids and i.kind not in ("photo", "when")][:n]
    copies = [replace(i, qid=f"cand-{n}", source="proposed", status="candidate") for n, i in enumerate(good)]
    save_items(path, items + copies)
    return copies


def test_mechanical_checks_catch_broken_questions_without_a_model(indexed_cfg: Config) -> None:
    from dataclasses import replace

    from imrag.eval.jury import duplicates, mechanical_checks

    engine = RagEngine.open(indexed_cfg)
    items = [i for i in load_items(eval_set_path(indexed_cfg)) if i.answerable and i.evidence_guids
             and i.kind not in ("photo", "when")]
    good = [i for i in items if not mechanical_checks(engine, i)]
    assert len(good) >= 0.9 * len(items)  # real synthetic questions pass
    item = good[0]
    assert mechanical_checks(engine, replace(item, question=item.question.rstrip("?") + " last week?")) == [
        "relative_date"]
    assert "relative_date" not in mechanical_checks(engine, replace(item, question="What happened on March 3 last week?"))
    assert "number_not_in_evidence" in mechanical_checks(engine, replace(item, answer="98765"))
    assert "answer_not_in_evidence" in mechanical_checks(engine, replace(item, answer="ultramarine spaceship"))
    twin = replace(item, qid="twin", question=item.question)
    assert duplicates([item, twin]) == {"twin"}
    engine.close()


def test_jury_needs_every_judge_and_skips_judges_after_mechanical_failures(indexed_cfg: Config) -> None:
    from dataclasses import replace

    from imrag.eval.dataset import attach_reviews, load_reviews, reviews_path
    from imrag.eval.jury import run_jury
    from imrag.eval.run import trust_label

    path = eval_set_path(indexed_cfg)
    candidates = _as_candidates(indexed_cfg, 3)
    items = load_items(path)
    by_qid = {i.qid: i for i in items}
    by_qid[candidates[1].qid].question = "A vague one?"  # the strict judge fails it
    by_qid[candidates[2].qid].question = candidates[2].question.rstrip("?") + " yesterday?"  # mechanical
    save_items(path, items)

    def strict(prompt: str, system: str | None, schema: Any) -> str:
        return scripted_reviewer(prompt, system, schema)

    def lenient(prompt: str, system: str | None, schema: Any) -> str:
        if "Proposed answer:" not in prompt:
            return json.dumps({"found": True, "answer": "same thing"})
        return json.dumps({"specific": True, "worth_asking": True, "supported": True, "same_fact": True})

    spec = indexed_cfg.model("reviewer")
    judges = [FakeGenerator(replace(spec, name="judge-a"), strict), FakeGenerator(replace(spec, name="judge-b"), lenient)]
    engine = RagEngine.open(indexed_cfg)
    stats = run_jury(indexed_cfg, engine, judges)
    assert (stats.reviewed, stats.passed, stats.failed, stats.failed_mechanical) == (3, 1, 2, 1)
    assert stats.judge_calls_saved == 2 and stats.split_votes == 1
    assert stats.reasons == {"vague": 1, "relative_date": 1}
    assert sum(len(j.prompts) for j in judges) == 2 * 2 * 2  # two questions judged, two judges, two steps each

    # A second run reuses everything; the votes are cached per judge.
    assert run_jury(indexed_cfg, engine, judges).already_reviewed == 3
    items = load_items(path)
    attach_reviews(items, load_reviews(reviews_path(indexed_cfg)))
    passed = [i for i in select(items, "all", auto_reviewed=True) if i.status == "candidate"]
    assert [i.qid for i in passed] == [candidates[0].qid]
    assert trust_label(passed, "dev").startswith("JURY")
    engine.close()


def test_jury_calibration_reports_catch_rates(indexed_cfg: Config) -> None:
    from imrag.eval.jury import BROKEN_KINDS, calibrate

    engine = RagEngine.open(indexed_cfg)
    judge = FakeGenerator(indexed_cfg.model("reviewer"), scripted_reviewer)
    report = calibrate(engine, [judge], load_items(eval_set_path(indexed_cfg)), 12)
    assert set(report["by_kind"]) == {"good", *BROKEN_KINDS}
    assert report["by_kind"]["relative_date"]["caught"] == 1.0  # caught without a model
    assert report["good_passed"] >= 0.9
    assert not any(item.question in json.dumps(report) for item in load_items(eval_set_path(indexed_cfg)))
    engine.close()
