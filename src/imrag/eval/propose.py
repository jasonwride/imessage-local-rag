"""Propose eval questions from real chunks, using a local model.

Nobody (and no cloud model) has to read the messages to bootstrap an eval
set: a local model on the Ollama host reads sampled chunks and proposes
question/answer pairs, each tied to the messages that state the answer. They
are saved as `candidate` items for you to approve, edit or reject with
`imrag eval label`. Until then, any result that uses them is provisional.

A proposal is kept only if it is grounded: its evidence numbers must point at
real messages in the excerpt, and the answer must share a content word or
number with those messages.
"""

from __future__ import annotations

import hashlib
import random
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from imrag.config import Config
from imrag.eval.dataset import EvalItem, eval_set_path, load_items, save_items, split_for
from imrag.index.store import ChunkRow
from imrag.llm import Generator, HostUnavailable, LLMError, generate_json
from imrag.log import describe_error, get_logger
from imrag.retrieval import Hit, RagEngine
from imrag.retrieval.answer import build_context

log = get_logger(__name__)

PROPOSE_PROMPT_VERSION = "v2"
_MIN_MESSAGES = 4
_MIN_CHARS = 200
_MAX_CHARS = 6000
_WORD = re.compile(r"[a-z0-9][a-z0-9:.'$-]*", re.IGNORECASE)
_COMMON = frozenset(
    ["the", "a", "an", "and", "or", "of", "to", "in", "on", "at", "for", "with", "is", "was", "are", "were", "it", "this", "that", "he", "she", "they", "we", "i", "you", "my", "your", "yes", "no", "not", "pm", "am", "me", "owner", "phone"]
)

_SYSTEM = (
    "You write evaluation questions for a search system over someone's personal text messages. "
    "Reply with JSON only."
)
_PROMPT = """Below is an excerpt from a text message conversation. Each message has a number. \
"{me}" is the owner of the phone, who will be the one asking the questions.

{context}

Write up to {limit} question/answer pairs that the owner might ask about their message history months \
later and that this excerpt answers.

Requirements:
- The answer must be a specific, checkable fact from the excerpt: who said or did something, when \
something happened, a time, place, name, amount, or a plan or decision that was agreed. No opinions, \
feelings or summaries.
- Ask about something worth remembering. Skip small talk, and do not ask about the chat itself (its \
name, or the exact minute a message was sent).
- Write the question in the first person, the way the owner would type it ("When did Sam say his \
flight lands?", "Where did Priya and I agree to meet?"). Never write "the owner".
- The question must make sense with no excerpt in front of the reader: name the person or group \
chat, and include the month and year when that is needed to tell this conversation from others.
- Paraphrase. Do not reuse the wording of the messages in the question.
- Keep the answer to a few words.
- "evidence" lists the numbers of the messages that state the answer.
- If the excerpt contains nothing like that, return an empty list. That is a good answer for most \
small talk.

{media}Reply as {{"pairs": [{{"question": "...", "answer": "...", "evidence": [numbers]}}]}}."""

# With --media: questions whose answer is in a photo, a video or a voice message, which the
# windows show as "[photo: ...]", "[video: ...]" and "[voice message: ...]".
_MEDIA_RULES = """Only for this excerpt: every question must be about what a [photo: ...] or [video: ...] \
shows (text or numbers in it, what or who is in it) or what a [voice message: ...] says, and its answer \
must come from inside those brackets. Refer to it the way the owner would remember it ("the photo \
Sam sent of the receipt", "Priya's voice message about the trip"). "evidence" must include that message.

"""
_MEDIA_MARKERS = ("[photo: ", "[video: ", "[voice message: ")

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "pairs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "answer": {"type": "string"},
                    "evidence": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["question", "answer", "evidence"],
            },
        }
    },
    "required": ["pairs"],
}


@dataclass
class ProposeStats:
    chunks_sampled: int = 0
    chunks_with_proposals: int = 0
    proposed: int = 0
    kept: int = 0
    dropped_bad_evidence: int = 0
    dropped_ungrounded: int = 0
    dropped_duplicate: int = 0
    dropped_not_media: int = 0  # --media: the evidence holds no photo, video or voice reading
    model_errors: int = 0
    seconds: float = 0.0


def _content_words(text: str) -> set[str]:
    return {w.lower().strip(".'") for w in _WORD.findall(text)} - _COMMON


def is_grounded(answer: str, evidence_text: str) -> bool:
    """True if the answer shares at least one content word or number with the evidence."""
    return bool(_content_words(answer) & _content_words(evidence_text))


def evidence_text(messages: Sequence[Any], tz: ZoneInfo) -> str:
    """Everything an answer may legitimately draw on: what was said, by whom, where and when.

    "Who said it?" and "when was that?" are checkable facts too, and their
    answers are a sender or a date rather than words from the message body.
    """
    parts = []
    for message in messages:
        moment = datetime.fromtimestamp(message.ts, tz)
        parts.append(" ".join([
            message.body, message.sender, message.conversation,
            moment.strftime("%A %B %-d %Y %b %-d %Y-%m-%d %-m/%-d/%Y %-I:%M %p %-I %p %H:%M"),
        ]))
    return " ".join(parts)


def _group_id(chunk: ChunkRow) -> str:
    """Questions from the same conversation-day share a group, hence a dev/test split."""
    return f"conv{chunk.conv_id}:day{chunk.start_ts // 86_400}"


def sample_chunks(
    engine: RagEngine, n: int, seed: int, exclude_groups: set[str], *, media: bool = False
) -> list[ChunkRow]:
    """Sample substantial chunks, spread across conversations (with `media`, only chunks
    that show what a photo, video or voice message holds).

    Conversations are weighted by the square root of their size, so the
    busiest chat does not supply every question.
    """
    sql = ("SELECT chunk_id, conv_id, start_ts, end_ts, n_messages, text FROM chunks "
           "WHERE n_messages >= ? AND length(text) BETWEEN ? AND ?")
    if media:
        sql += " AND (" + " OR ".join("instr(text, ?) > 0" for _ in _MEDIA_MARKERS) + ")"
    rows = engine.store.conn.execute(
        sql + " ORDER BY chunk_id", (_MIN_MESSAGES, _MIN_CHARS, _MAX_CHARS, *(_MEDIA_MARKERS if media else ())),
    ).fetchall()
    by_conv: dict[int, list[ChunkRow]] = {}
    for row in rows:
        chunk = ChunkRow(*row)
        if _group_id(chunk) not in exclude_groups:
            by_conv.setdefault(chunk.conv_id, []).append(chunk)

    rng = random.Random(seed)
    for chunks in by_conv.values():
        rng.shuffle(chunks)
    picked: list[ChunkRow] = []
    conv_ids = sorted(by_conv)
    while len(picked) < n and conv_ids:
        weights = [len(by_conv[conv_id]) ** 0.5 for conv_id in conv_ids]
        conv_id = rng.choices(conv_ids, weights=weights)[0]
        picked.append(by_conv[conv_id].pop())
        if not by_conv[conv_id]:
            conv_ids.remove(conv_id)
    return picked


def propose_candidates(
    cfg: Config,
    engine: RagEngine,
    generator: Generator,
    *,
    n_chunks: int,
    per_chunk: int = 2,
    seed: int | None = None,
    media: bool = False,
) -> ProposeStats:
    """Ask the proposer model for questions about `n_chunks` sampled chunks; append candidates.

    `media`: questions whose answer is in a photo, video or voice message (kind "photo" or
    "voice"). Needs an index built with media readings (`chunking.captions = true`).
    """
    path = eval_set_path(cfg)
    items = load_items(path)
    known_questions = {item.question.strip().lower() for item in items}
    used_groups = {item.group for item in items}
    test_fraction = float(cfg.section("eval").get("test_fraction", 0.3))
    stats = ProposeStats()
    started = time.time()

    chunks = sample_chunks(engine, n_chunks, seed if seed is not None else int(time.time()), used_groups,
                           media=media)
    try:
        for chunk in chunks:
            stats.chunks_sampled += 1
            context, numbered = build_context(
                engine.app, engine.store, [Hit(chunk, 1.0)], tz=engine.tz, my_name=engine.my_name,
                max_chars=10**9,
            )
            if not numbered:
                continue
            prompt = _PROMPT.format(me=engine.my_name, context=context, limit=per_chunk,
                                    media=_MEDIA_RULES if media else "")
            try:
                reply = generate_json(generator, prompt, _SCHEMA, system=_SYSTEM)
            except HostUnavailable:
                raise  # the host is gone: stop, keeping what we have
            except LLMError as exc:
                stats.model_errors += 1
                log.warning("proposal failed for one chunk (%s)", describe_error(exc))
                continue

            pairs = reply.get("pairs", [])
            kept_here = 0
            for pair in pairs[:per_chunk] if isinstance(pairs, list) else []:
                if not isinstance(pair, dict):
                    continue
                stats.proposed += 1
                question = str(pair.get("question", "")).strip()
                answer = str(pair.get("answer", "")).strip()
                evidence = [n for n in pair.get("evidence", []) if isinstance(n, int) and n in numbered]
                if not question or not answer or not evidence:
                    stats.dropped_bad_evidence += 1
                    continue
                if not is_grounded(answer, evidence_text([numbered[n] for n in evidence], engine.tz)):
                    stats.dropped_ungrounded += 1
                    continue
                kind = "other"
                if media:
                    bodies = " ".join(numbered[n].body for n in evidence)
                    if "[voice message: " in bodies:
                        kind = "voice"
                    elif "[photo: " in bodies or "[video: " in bodies:
                        kind = "photo"
                    else:
                        stats.dropped_not_media += 1
                        continue
                if question.lower() in known_questions:
                    stats.dropped_duplicate += 1
                    continue
                known_questions.add(question.lower())
                group = _group_id(chunk)
                digest = hashlib.sha1(f"{group}|{question}".encode()).hexdigest()[:10]
                items.append(EvalItem(
                    qid=f"real-{digest}",
                    question=question,
                    answer=answer,
                    evidence_guids=[numbered[n].guid for n in evidence],
                    kind=kind,
                    group=group,
                    split=split_for(group, test_fraction),
                    source="proposed",
                    status="candidate",
                    note=f"proposer={generator.spec.name} prompt={PROPOSE_PROMPT_VERSION}",
                ))
                stats.kept += 1
                kept_here += 1
            stats.chunks_with_proposals += bool(kept_here)
            save_items(path, items)  # after every chunk: an interrupted run loses nothing
    finally:
        stats.seconds = round(time.time() - started, 1)
    return stats
