"""Run the eval: retrieval hit rate, and (optionally) end-to-end answer quality.

Reports and saved run files contain question ids, ranks and scores only —
never question or message text — so they are safe to print and to quote in
DECISIONS.md.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from imrag.config import Config
from imrag.eval.dataset import EvalItem
from imrag.eval.metrics import (
    bootstrap_ci,
    contains_all,
    first_hit_rank,
    mean_reciprocal_rank,
    recall_at_k,
)
from imrag.llm import Generator, LLMError, generate_json
from imrag.retrieval import RagEngine

_JUDGE_SYSTEM = (
    "You grade an answer about someone's text message history against the known correct answer. "
    "Reply with JSON only."
)
_JUDGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"verdict": {"type": "string", "enum": ["correct", "incorrect"]}},
    "required": ["verdict"],
}
JUDGE_PROMPT_VERSION = "v1"


def trust_label(items: Sequence[EvalItem], split: str) -> str:
    """How much trust the numbers deserve."""
    candidates = [item for item in items if item.status == "candidate"]
    if any(item.review != "pass" for item in candidates):
        return "PROVISIONAL (includes unreviewed candidates)"
    if candidates and all(item.reviewer.startswith("jury:") for item in candidates):
        return "JURY (candidates passed mechanical checks and every judge of a local jury, not a human)"
    if candidates:
        return "AUTO-REVIEWED (candidates passed by a second local model, not by a human)"
    if items and all(item.source == "synthetic" for item in items):
        return "SYNTHETIC fixture"
    return f"labeled real data ({split})"


def run_retrieval_eval(engine: RagEngine, items: Sequence[EvalItem], ks: Sequence[int]) -> dict[str, Any]:
    """Score retrieval on the answerable questions in `items`."""
    answerable = [item for item in items if item.answerable and item.evidence_guids]
    depth = max(ks)
    records: list[dict[str, Any]] = []
    started = time.time()
    for item in answerable:
        result = engine.search(item.question, top_k=depth)
        members = engine.store.chunk_messages([hit.chunk.chunk_id for hit in result.hits])
        retrieved = [{guid for _, guid in members[hit.chunk.chunk_id]} for hit in result.hits]
        records.append({
            "qid": item.qid,
            "kind": item.kind,
            "rank": first_hit_rank(retrieved, set(item.evidence_guids)),
            "best_vector_score": round(result.best_vector_score, 4) if result.best_vector_score is not None else None,
        })
    seconds = time.time() - started

    def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
        ranks = [row["rank"] for row in rows]
        out: dict[str, Any] = {"n": len(rows)}
        for k in ks:
            out[f"recall@{k}"] = round(recall_at_k(ranks, k), 4)
        out["mrr"] = round(mean_reciprocal_rank(ranks), 4)
        return out

    overall = summarize(records)
    hits_at_5 = [1.0 if r["rank"] and r["rank"] <= 5 else 0.0 for r in records]
    low, high = bootstrap_ci(hits_at_5)
    overall["recall@5_ci95"] = [round(low, 4), round(high, 4)]
    kinds = sorted({record["kind"] for record in records})
    return {
        "metrics": overall,
        "by_kind": {kind: summarize([r for r in records if r["kind"] == kind]) for kind in kinds},
        "seconds_per_question": round(seconds / len(records), 4) if records else None,
        "records": records,
    }


def judge_answer(judge: Generator, question: str, gold: str, answer: str) -> bool:
    """Ask a local model whether `answer` states the same fact as `gold`."""
    prompt = (
        f"Question: {question}\nCorrect answer: {gold}\nAnswer to grade: {answer}\n\n"
        'Is the graded answer correct, i.e. does it state the same fact as the correct answer? '
        'Extra detail is fine; a different or missing fact is incorrect. Reply {"verdict": "correct"} '
        'or {"verdict": "incorrect"}.'
    )
    return generate_json(judge, prompt, _JUDGE_SCHEMA, system=_JUDGE_SYSTEM).get("verdict") == "correct"


def run_answer_eval(
    engine: RagEngine,
    items: Sequence[EvalItem],
    *,
    judge: Generator | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """Score end-to-end answers: correctness, citations and abstention.

    An answerable question is correct when the answer contains every
    `must_include` string; questions without such strings are graded by the
    `judge` model. An unanswerable question is correct when the system says
    it found nothing.
    """
    records = []
    started = time.time()
    for index, item in enumerate(items, start=1):
        record: dict[str, Any] = {"qid": item.qid, "kind": item.kind, "answerable": item.answerable}
        try:
            answer = engine.ask(item.question)
        except LLMError as exc:
            record.update(status="error", correct=False, error=type(exc).__name__)
            records.append(record)
            continue
        record["status"] = answer.status
        record["best_vector_score"] = (
            round(answer.best_vector_score, 4) if answer.best_vector_score is not None else None
        )
        cited = {citation.guid for citation in answer.citations}
        if item.answerable:
            if not answer.found:
                correct = False
            elif item.must_include:
                correct = contains_all(answer.text, item.must_include)
            elif judge is not None:
                correct = judge_answer(judge, item.question, item.answer, answer.text)
            else:
                correct = False
                record["ungraded"] = True
            record["correct"] = correct
            record["cited_evidence"] = bool(cited & set(item.evidence_guids))
            record["citation_precision"] = (
                round(len(cited & set(item.evidence_guids)) / len(cited), 3) if cited else None
            )
        else:
            record["correct"] = not answer.found
        records.append(record)
        if progress:
            progress(index, len(items))
    seconds = time.time() - started

    answerable = [r for r in records if r["answerable"]]
    unanswerable = [r for r in records if not r["answerable"]]
    answered = [r for r in answerable if r["status"] in ("answered", "answered_uncited")]

    def rate(rows: list[dict[str, Any]], key: str) -> float | None:
        return round(sum(1 for r in rows if r.get(key)) / len(rows), 4) if rows else None

    precisions = [r["citation_precision"] for r in answered if r.get("citation_precision") is not None]
    return {
        "metrics": {
            "n": len(records),
            "answer_accuracy": rate(answerable, "correct"),
            "false_abstention_rate": round(
                sum(1 for r in answerable if r["status"] == "not_found") / len(answerable), 4
            ) if answerable else None,
            "cited_evidence_rate": rate(answered, "cited_evidence"),
            "citation_precision": round(sum(precisions) / len(precisions), 4) if precisions else None,
            "uncited_answers": sum(1 for r in answered if r["status"] == "answered_uncited"),
            "abstention_accuracy": rate(unanswerable, "correct"),
            "n_answerable": len(answerable),
            "n_unanswerable": len(unanswerable),
            "errors": sum(1 for r in records if r["status"] == "error"),
            "ungraded": sum(1 for r in records if r.get("ungraded")),
        },
        "seconds_per_question": round(seconds / len(records), 2) if records else None,
        "records": records,
    }


def save_run(cfg: Config, name: str, payload: dict[str, Any]) -> Path:
    """Write a run report (ids and numbers only) under data/eval/runs/."""
    directory = cfg.paths.eval_dir / "runs"
    directory.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_." else "-" for c in name)
    path = directory / f"{time.strftime('%Y%m%d-%H%M%S')}_{safe}.json"
    path.write_text(json.dumps(payload, indent=2))
    return path


def run_eval(
    cfg: Config,
    engine: RagEngine,
    items: Sequence[EvalItem],
    *,
    split: str,
    name: str,
    answers: bool = False,
    judge: Generator | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """Retrieval eval (always) and answer eval (when `answers`), saved as one report."""
    ks = [int(k) for k in cfg.section("eval").get("ks", [1, 3, 5, 10])]
    report: dict[str, Any] = {
        "name": name,
        "split": split,
        "trust": trust_label(items, split),
        "index_id": engine.store.spec.index_id,
        "embedding_model": engine.store.spec.embedding_model,
        "retrieval_settings": asdict(engine.settings),
        "retrieval": run_retrieval_eval(engine, items, ks),
    }
    if answers:
        report["answer_model"] = cfg.model("answer").name
        report["answers"] = run_answer_eval(engine, items, judge=judge, progress=progress)
    if split == "test":
        # The test set is for final confirmation only. Every use is logged so it stays honest.
        log_path = cfg.paths.eval_dir / "test_set_uses.log"
        with log_path.open("a") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{name}\t{report['index_id']}\n")
    report["saved_to"] = str(save_run(cfg, name, report))
    return report
