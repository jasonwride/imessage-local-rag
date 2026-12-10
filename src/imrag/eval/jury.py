"""A jury of local models reviews the drafted eval questions (DECISIONS.md, the jury).

The owner does not label the drafted questions by hand, and a cloud model may not
read them, so the review is local and built to be checked:

1. Mechanical checks, no model: numbers in the proposed answer must appear in
   the cited messages, at least half of its words too (names and dates count,
   since the evidence lines carry sender and day), the question must not
   depend on when it is asked ("last week" with no date), and it must not be a
   near-copy of another question about the same messages.
2. Judges from model families other than the drafter's (qwen), each running
   the existing two-step review (answer blind, then the checklist). A question
   passes only if every judge passes it. Judges are not called for questions
   that already failed step 1.

Per-judge verdicts are cached in `jury.jsonl`; the combined verdict goes to
`reviews.jsonl` like the single reviewer's (the latest line per question
wins), marked with the jury's name, so `--auto-reviewed` uses it unchanged and
results are labeled JURY.

`calibrate` measures the jury on synthetic data: good questions, plus copies
broken on purpose (wrong answer, wrong evidence, vague, date-relative). Nothing
here prints message text; only counts and reason codes.
"""

from __future__ import annotations

import json
import random
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from imrag.config import Config
from imrag.eval.dataset import (
    EvalItem,
    append_review,
    eval_set_path,
    fingerprint,
    load_items,
    reviews_path,
)
from imrag.eval.label import evidence_view
from imrag.eval.review import review_one
from imrag.llm import Generator, HostUnavailable, LLMError
from imrag.log import describe_error, get_logger
from imrag.retrieval import RagEngine
from imrag.retrieval.answer import index_caption_source

log = get_logger(__name__)

JURY_PROMPT_VERSION = "jury-v1"
DEFAULT_JUDGES = ("gemma4:12b-it-qat", "ministral-3:14b")  # not qwen: qwen drafted the questions
WORD_SHARE = 0.5  # at least this share of the answer's words must be in the evidence
DUPLICATE_OVERLAP = 0.6  # word overlap (Jaccard) above which two questions on the same evidence are one

_STOP = set(["the", "and", "for", "are", "was", "were", "with", "that", "this", "from", "you", "your", "they", "them", "their", "what", "when", "where", "who", "which", "why", "how", "did", "does", "doing", "done", "has", "have", "had", "will", "would", "could", "should", "can", "not", "but", "its", "into", "about", "over", "then", "than", "there", "just", "also", "been", "being", "very", "much", "some", "any", "all", "our", "out", "one", "two", "get", "got", "said", "says", "say"])
_MONTHS = {m: m[:3] for m in (
    ["january", "february", "march", "april", "june", "july", "august", "september", "october", "november", "december"])}
_DAYS = {d: d[:3] for d in ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]}
_RELATIVE = re.compile(
    r"\b(yesterday|today|tonight|tomorrow|recently|the other day|"
    r"(this|last|next) (morning|afternoon|evening|night|week|weekend|month|year)|"
    r"\d+ (days|weeks|months|years) ago)\b",
    re.IGNORECASE,
)
_DATED = re.compile(
    r"\b(19|20)\d\d\b|\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.? \d", re.IGNORECASE
)


def words(text: str) -> set[str]:
    """Content words, lowercased, with month and weekday names shortened as the evidence prints them."""
    tokens = re.findall(r"[a-z0-9]+", text.lower().replace("’", "'").replace("'", ""))
    out = set()
    for token in tokens:
        token = _MONTHS.get(token, _DAYS.get(token, token))
        if len(token) >= 3 and token not in _STOP:
            out.add(token)
    return out


def numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+", text))


def evidence_text(app: sqlite3.Connection, item: EvalItem, engine: RagEngine) -> str:
    """The cited messages with their sender, time and day header, no surrounding context."""
    return "\n".join(evidence_view(
        app, item.evidence_guids, engine.tz, engine.my_name, context=0, mark=False,
        media=index_caption_source(engine.store)))


def mechanical_checks(engine: RagEngine, item: EvalItem) -> list[str]:
    """Reason codes for problems found without a model ([] = none)."""
    reasons = []
    if _RELATIVE.search(item.question) and not _DATED.search(item.question):
        reasons.append("relative_date")
    if item.answerable and item.evidence_guids:
        evidence = evidence_text(engine.app, item, engine)
        if not numbers(item.answer) <= numbers(evidence):
            reasons.append("number_not_in_evidence")
        answer_words = words(item.answer)
        checked = answer_words and item.kind != "when"  # dates are checked by their numbers
        if checked and len(answer_words & words(evidence)) / len(answer_words) < WORD_SHARE:
            reasons.append("answer_not_in_evidence")
        if answer_words and answer_words <= words(item.question):
            reasons.append("answer_in_question")
    return reasons


def duplicates(items: list[EvalItem]) -> set[str]:
    """qids of questions that repeat an earlier question about the same messages."""
    seen: dict[tuple[str, ...], list[set[str]]] = {}
    dupes = set()
    for item in items:
        key = tuple(sorted(item.evidence_guids))
        q = words(item.question)
        earlier = seen.setdefault(key, [])
        if key and any(q and len(q & other) / len(q | other) >= DUPLICATE_OVERLAP for other in earlier):
            dupes.add(item.qid)
        earlier.append(q)
    return dupes


# --- Judges -------------------------------------------------------------------------


def jury_path(cfg: Config) -> Path:
    return cfg.paths.eval_dir / "jury.jsonl"


def load_votes(path: Path) -> dict[tuple[str, str, str], dict[str, Any]]:
    """(qid, fingerprint, judge) -> latest vote record."""
    votes: dict[tuple[str, str, str], dict[str, Any]] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip():
                record = json.loads(line)
                if record.get("prompt") == JURY_PROMPT_VERSION:
                    votes[(record["qid"], record["fingerprint"], record["judge"])] = record
    return votes


@dataclass
class JuryStats:
    candidates: int = 0
    already_reviewed: int = 0
    reviewed: int = 0
    passed: int = 0
    failed: int = 0
    failed_mechanical: int = 0
    judge_calls_saved: int = 0  # judges not asked because the mechanical checks already failed
    reasons: dict[str, int] = field(default_factory=dict)
    passes_by_judge: dict[str, int] = field(default_factory=dict)
    split_votes: int = 0  # judges disagreed
    model_errors: int = 0
    seconds: float = 0.0


def judge_item(
    engine: RagEngine, judges: list[Generator], item: EvalItem, mechanical: list[str],
    votes: dict[tuple[str, str, str], dict[str, Any]], vote_file: Path | None,
) -> tuple[str, list[str], dict[str, str]]:
    """Combined verdict, reason codes and each judge's verdict for one question."""
    if mechanical:
        return "fail", mechanical, {}
    by_judge: dict[str, str] = {}
    reasons: list[str] = []
    fp = fingerprint(item)
    for judge in judges:
        key = (item.qid, fp, judge.spec.name)
        if key not in votes:
            verdict, codes = review_one(engine, judge, item)
            votes[key] = {"qid": item.qid, "fingerprint": fp, "judge": judge.spec.name, "verdict": verdict,
                          "reasons": codes, "prompt": JURY_PROMPT_VERSION, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
            if vote_file is not None:
                append_review(vote_file, votes[key])
        by_judge[judge.spec.name] = votes[key]["verdict"]
        reasons += [f"{code}" for code in votes[key]["reasons"]]
    verdict = "pass" if all(v == "pass" for v in by_judge.values()) else "fail"
    return verdict, sorted(set(reasons)), by_judge


def jury_name(judges: list[Generator]) -> str:
    return "jury:" + "+".join(judge.spec.name for judge in judges)


def run_jury(
    cfg: Config, engine: RagEngine, judges: list[Generator], *, limit: int | None = None, redo: bool = False,
    labeled: bool = False,
) -> JuryStats:
    """Review unlabeled candidates (and with `labeled`, the owner's labeled drafts, for agreement)."""
    from imrag.eval.dataset import load_reviews

    items = load_items(eval_set_path(cfg))
    reviews = load_reviews(reviews_path(cfg))
    votes = load_votes(jury_path(cfg))
    name = jury_name(judges)
    dupes = duplicates([i for i in items if i.source == "proposed" and i.status != "rejected"])
    stats = JuryStats()
    reasons: Counter[str] = Counter()
    by_judge: Counter[str] = Counter()
    started = time.time()
    try:
        todo: list[tuple[EvalItem, list[str]]] = []
        for item in items:
            jason_labeled = item.source == "proposed" and item.status in ("approved", "rejected")
            if item.status != "candidate" and not (labeled and jason_labeled):
                continue
            stats.candidates += 1
            current = reviews.get(item.qid)
            if (not redo and current and current.get("reviewer") == name
                    and current.get("fingerprint") == fingerprint(item)):
                stats.already_reviewed += 1
                continue
            if limit is None or len(todo) < limit:
                todo.append((item, mechanical_checks(engine, item) + (["duplicate"] if item.qid in dupes else [])))

        # One judge at a time over every question: only one judge fits in the PC's GPU, and
        # alternating judges per question reloaded a model on every call (2026-12-08).
        broken: set[str] = set()
        for judge in judges:
            for item, mechanical in todo:
                if mechanical or item.qid in broken:
                    continue
                try:
                    judge_item(engine, [judge], item, [], votes, jury_path(cfg))
                except HostUnavailable:
                    raise  # the host is gone: stop; every vote so far is saved
                except LLMError as exc:
                    broken.add(item.qid)
                    stats.model_errors += 1
                    log.warning("jury failed on one question (%s)", describe_error(exc))

        for item, mechanical in todo:
            if item.qid in broken:
                continue
            verdict, codes, verdicts = judge_item(engine, judges, item, mechanical, votes, jury_path(cfg))
            append_review(reviews_path(cfg), {
                "qid": item.qid, "fingerprint": fingerprint(item), "verdict": verdict, "reasons": codes,
                "reviewer": name, "prompt": JURY_PROMPT_VERSION, "votes": verdicts,
                "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            })
            stats.reviewed += 1
            stats.passed += verdict == "pass"
            stats.failed += verdict == "fail"
            stats.failed_mechanical += bool(mechanical)
            stats.judge_calls_saved += len(judges) if mechanical else 0
            stats.split_votes += len(set(verdicts.values())) > 1
            by_judge.update(j for j, v in verdicts.items() if v == "pass")
            reasons.update(codes)
    finally:
        stats.reasons = dict(reasons.most_common())
        stats.passes_by_judge = dict(by_judge)
        stats.seconds = round(time.time() - started, 1)
    return stats


# --- Calibration on synthetic data ---------------------------------------------------

_VAGUE = ("What did they decide?", "What happened after that?", "What was the plan?", "What did they say about it?")
BROKEN_KINDS = ("wrong_answer", "wrong_evidence", "vague", "relative_date")


def broken_copies(good: list[EvalItem], pool: list[EvalItem], rng: random.Random) -> list[tuple[EvalItem, str]]:
    """One copy of each good question broken in one way, cycling through the kinds of breakage."""
    out = []
    for n, item in enumerate(good):
        kind = BROKEN_KINDS[n % len(BROKEN_KINDS)]
        others = [o for o in pool if o.qid != item.qid and o.answer.strip().lower() != item.answer.strip().lower()]
        if kind == "wrong_answer":
            same_kind = [o for o in others if o.kind == item.kind] or others
            bad = replace(item, answer=rng.choice(same_kind).answer)
        elif kind == "wrong_evidence":
            elsewhere = [o for o in others if not set(o.evidence_guids) & set(item.evidence_guids)]
            bad = replace(item, evidence_guids=list(rng.choice(elsewhere).evidence_guids))
        elif kind == "vague":
            bad = replace(item, question=rng.choice(_VAGUE))
        else:
            bad = replace(item, question=item.question.rstrip("?").rstrip() + " last week?")
        out.append((replace(bad, qid=f"{item.qid}~{kind}"), kind))
    return out


def calibrate(engine: RagEngine, judges: list[Generator], items: list[EvalItem], n: int, seed: int = 0
              ) -> dict[str, Any]:
    """How often the jury passes good synthetic questions and catches broken copies of them."""
    pool = [i for i in items if i.source == "synthetic" and i.status == "approved" and i.answerable
            and i.evidence_guids and i.kind != "photo"]  # photo answers are in pictures, not in text
    if len(pool) < 8:
        raise ValueError("calibration needs the synthetic eval set (run with --synthetic)")
    rng = random.Random(seed)
    good = rng.sample(pool, min(n, len(pool)))
    cases = [(item, "good") for item in good] + broken_copies(good, pool, rng)
    votes: dict[tuple[str, str, str], dict[str, Any]] = {}
    outcome: dict[str, Counter[str]] = {}
    mechanical_caught: Counter[str] = Counter()
    started = time.time()
    checked = [(item, kind, mechanical_checks(engine, item)) for item, kind in cases]
    for judge in judges:  # one judge at a time, so the model host does not swap models per question
        for item, _kind, mechanical in checked:
            if not mechanical:
                judge_item(engine, [judge], item, [], votes, None)
    for item, kind, mechanical in checked:
        verdict, _codes, _ = judge_item(engine, judges, item, mechanical, votes, None)
        outcome.setdefault(kind, Counter())[verdict] += 1
        mechanical_caught[kind] += bool(mechanical)
    table = {}
    for kind, counts in outcome.items():
        total = sum(counts.values())
        share = counts["pass"] / total if kind == "good" else counts["fail"] / total
        table[kind] = {"n": total, "passed" if kind == "good" else "caught": round(share, 3),
                       "caught_without_a_model": mechanical_caught[kind]}
    broken = [k for k in table if k != "good"]
    caught = sum(outcome[k]["fail"] for k in broken)
    total_broken = sum(sum(outcome[k].values()) for k in broken)
    return {
        "judges": [j.spec.name for j in judges], "prompt": JURY_PROMPT_VERSION, "seed": seed,
        "good_passed": table.get("good", {}).get("passed"),
        "broken_caught": round(caught / total_broken, 3) if total_broken else None,
        "by_kind": table, "seconds": round(time.time() - started, 1),
    }
