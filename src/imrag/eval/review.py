"""A second opinion on proposed eval questions, from a different local model.

The proposer (one model) drafts questions from real messages; nobody has
checked them. This module has another model (the `reviewer` role) check each
candidate in two steps, so that it is not just agreeing with what it is shown:

1. Answer the question itself from the messages, without seeing the drafted
   answer or which messages were marked as evidence.
2. With the drafted answer and the marked evidence in front of it, go through
   a checklist: is the question specific, is it worth asking, do the marked
   messages support the answer, and do the two answers state the same fact?

A candidate passes only if every check holds. Verdicts are stored with
content-free reason codes in `reviews.jsonl`; nothing here prints message
text. It is still models judging models: this filters out junk, it does not
replace the owner's labels.
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from imrag.config import Config
from imrag.eval.dataset import (
    EvalItem,
    append_review,
    attach_reviews,
    eval_set_path,
    fingerprint,
    load_items,
    load_reviews,
    reviews_path,
)
from imrag.eval.label import evidence_view
from imrag.llm import Generator, HostUnavailable, LLMError, generate_json
from imrag.log import describe_error, get_logger
from imrag.retrieval import RagEngine
from imrag.retrieval.answer import index_caption_source

log = get_logger(__name__)

REVIEW_PROMPT_VERSION = "v1"
_CONTEXT_MESSAGES = 6  # messages shown on each side of the evidence

_SYSTEM = (
    "You check evaluation questions for a search system over someone's personal text messages. "
    "Be strict. Reply with JSON only."
)

_ANSWER_PROMPT = """Below is part of a text message conversation. "{me}" is the owner of the phone.

{context}

Question from {me}: {question}

Answer from these messages only, in a few words. If they do not state the answer, set "found" to false.
Reply as {{"found": true or false, "answer": "..."}}."""

_ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"found": {"type": "boolean"}, "answer": {"type": "string"}},
    "required": ["found", "answer"],
}

_CHECK_PROMPT = """Below is part of a text message conversation. "{me}" is the owner of the phone. \
Messages marked ">" were cited as the evidence.

{context}

Someone wrote this question and answer for testing a search system over {me}'s messages:
Question: {question}
Proposed answer: {proposed}

Another reader, without seeing the proposed answer, answered: {independent}

Check each point:
- "specific": the question points to one particular moment or fact. A reader who sees only the \
question, months later, would know what it is about. Vague questions ("what did they decide?") fail.
- "worth_asking": a person might really want to look this up later. Throwaway chatter ("when did \
someone say lol?") fails.
- "supported": the messages marked ">" state the proposed answer. A misreading (for example, \
mixing up who said what, or where someone went versus where they should have gone) fails.
- "same_fact": the proposed answer and the other reader's answer state the same fact, even if \
worded differently.

Reply as {{"specific": bool, "worth_asking": bool, "supported": bool, "same_fact": bool}}."""

_CHECK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "specific": {"type": "boolean"},
        "worth_asking": {"type": "boolean"},
        "supported": {"type": "boolean"},
        "same_fact": {"type": "boolean"},
    },
    "required": ["specific", "worth_asking", "supported", "same_fact"],
}

# Checklist key -> reason code recorded when it fails.
_REASONS = {"specific": "vague", "worth_asking": "trivial", "supported": "unsupported", "same_fact": "disagree"}


@dataclass
class ReviewStats:
    candidates: int = 0
    already_reviewed: int = 0
    reviewed: int = 0
    passed: int = 0
    failed: int = 0
    reasons: dict[str, int] = field(default_factory=dict)  # codes only, never text
    model_errors: int = 0
    seconds: float = 0.0


def review_one(engine: RagEngine, reviewer: Generator, item: EvalItem) -> tuple[str, list[str]]:
    """Return ("pass" | "fail", reason codes) for one candidate."""
    plain = "\n".join(evidence_view(
        engine.app, item.evidence_guids, engine.tz, engine.my_name, context=_CONTEXT_MESSAGES, mark=False,
        media=index_caption_source(engine.store),
    ))
    own = generate_json(
        reviewer,
        _ANSWER_PROMPT.format(me=engine.my_name, context=plain, question=item.question),
        _ANSWER_SCHEMA,
        system=_SYSTEM,
    )
    if not own.get("found"):
        return "fail", ["not_found"]

    marked = "\n".join(evidence_view(
        engine.app, item.evidence_guids, engine.tz, engine.my_name, context=_CONTEXT_MESSAGES, mark=True,
        media=index_caption_source(engine.store),
    ))
    checks = generate_json(
        reviewer,
        _CHECK_PROMPT.format(
            me=engine.my_name, context=marked, question=item.question, proposed=item.answer,
            independent=str(own.get("answer", "")).strip() or "(nothing)",
        ),
        _CHECK_SCHEMA,
        system=_SYSTEM,
    )
    reasons = [code for key, code in _REASONS.items() if checks.get(key) is not True]
    return ("fail" if reasons else "pass"), reasons


def review_candidates(
    cfg: Config, engine: RagEngine, reviewer: Generator, *, limit: int | None = None, redo: bool = False,
    labeled: bool = False,
) -> ReviewStats:
    """Review unlabeled candidates that have no current verdict; append verdicts as they come.

    With `labeled`, also review drafted questions the owner already approved or rejected. Those verdicts
    change nothing about which questions are used; they measure how often the reviewer
    agrees with him (`imrag eval stats`, "reviewer_vs_jason").
    """
    items = load_items(eval_set_path(cfg))
    path = reviews_path(cfg)
    attach_reviews(items, load_reviews(path))
    stats = ReviewStats()
    reasons: Counter[str] = Counter()
    started = time.time()
    try:
        for item in items:
            jason_labeled = item.source == "proposed" and item.status in ("approved", "rejected")
            if item.status != "candidate" and not (labeled and jason_labeled):
                continue
            stats.candidates += 1
            if item.review and not redo:
                stats.already_reviewed += 1
                continue
            if limit is not None and stats.reviewed + stats.model_errors >= limit:
                continue
            try:
                verdict, codes = review_one(engine, reviewer, item)
            except HostUnavailable:
                raise  # the host is gone: stop; verdicts so far are saved
            except LLMError as exc:
                stats.model_errors += 1
                log.warning("review failed for one question (%s)", describe_error(exc))
                continue
            append_review(path, {
                "qid": item.qid, "fingerprint": fingerprint(item), "verdict": verdict, "reasons": codes,
                "reviewer": reviewer.spec.name, "prompt": REVIEW_PROMPT_VERSION,
                "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            })
            stats.reviewed += 1
            stats.passed += verdict == "pass"
            stats.failed += verdict == "fail"
            reasons.update(codes)
    finally:
        stats.reasons = dict(reasons.most_common())
        stats.seconds = round(time.time() - started, 1)
    return stats
