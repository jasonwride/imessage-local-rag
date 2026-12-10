"""Answer a question from retrieved chunks, citing specific messages and dates.

The context shown to the model is rebuilt from the *messages* behind the
retrieved chunks (not the chunk text): each message gets a number, a local
timestamp and a speaker, overlapping chunks are merged, and the model must
return the numbers it relied on. Citations that do not correspond to a
message in the context are discarded, so a citation always points at a real
message. If nothing relevant was retrieved, or the model says the excerpts do
not contain the answer, the result is "not found" rather than a guess.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from imrag.chunking.render import attachment_text, caption_texts
from imrag.index.store import IndexStore
from imrag.llm import Generator, generate_json
from imrag.retrieval.search import Hit, SearchResult

PROMPT_VERSIONS = ("v1",)
NOT_FOUND_TEXT = "I couldn't find anything about that in your messages."
_BLOCK_GAP_SECONDS = 2 * 3600  # messages further apart than this are shown as separate excerpts

_SYSTEM_V1 = """You answer questions about the user's own text message history, using only the numbered \
message excerpts provided. The user is "{me}" in the excerpts.

Rules:
1. Use only what the excerpts state. Do not guess and do not use outside knowledge.
2. If the excerpts do not state the answer, set "found" to false. A conversation on a similar topic \
that does not actually contain the answer is not enough, and neither is a conversation with a \
different person or from a different time than the question asks about.
3. When the answer is there, give it in one or two sentences and mention the date of the message(s) \
you relied on.
4. In "citations", list the numbers of the messages that state the answer.
5. If messages disagree, trust the most recent one.
Reply with JSON only."""

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "found": {"type": "boolean"},
        "answer": {"type": "string"},
        "citations": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["found", "answer", "citations"],
}


@dataclass(frozen=True)
class Citation:
    msg_id: int
    guid: str
    ts: int
    when: str  # local time, e.g. "Tue Mar 5, 2024 6:02 PM"
    sender: str
    conversation: str
    text: str


@dataclass
class Answer:
    question: str
    status: str  # answered | answered_uncited | not_found
    text: str
    citations: list[Citation] = field(default_factory=list)
    hits: list[Hit] = field(default_factory=list)
    context_messages: int = 0
    best_vector_score: float | None = None  # top cosine similarity for the question (abstention signal)

    @property
    def found(self) -> bool:
        return self.status != "not_found"


@dataclass(frozen=True)
class _ContextMessage:
    msg_id: int
    guid: str
    ts: int
    conv_id: int
    conversation: str
    sender: str
    body: str


def index_caption_source(store: IndexStore) -> str | None:
    """The media readings an index was built with ("model|v1+apple-vision|v1"), or None."""
    source = json.loads(store.manifest("chunk_settings") or "{}").get("captions")
    return str(source) if source else None


def build_context(
    app: sqlite3.Connection,
    store: IndexStore,
    hits: list[Hit],
    *,
    tz: ZoneInfo,
    my_name: str,
    max_chars: int,
) -> tuple[str, dict[int, _ContextMessage]]:
    """Render the messages behind `hits`. Returns (context text, number -> message)."""
    # Take chunks best-first until the character budget is used.
    chosen: list[Hit] = []
    used = 0
    for hit in hits:
        if chosen and used + len(hit.chunk.text) > max_chars:
            break
        chosen.append(hit)
        used += len(hit.chunk.text)

    members = store.chunk_messages([hit.chunk.chunk_id for hit in chosen])
    first_rank: dict[int, int] = {}  # msg_id -> rank of the best chunk containing it
    for rank, hit in enumerate(chosen):
        for msg_id, _ in members[hit.chunk.chunk_id]:
            first_rank.setdefault(msg_id, rank)
    if not first_rank:
        return "", {}

    ids = sorted(first_rank)
    # Photos read the way the index's windows read them (with captions only if it was built with them).
    caption_source = index_caption_source(store)
    rows = app.execute(
        "SELECT m.msg_id, m.guid, m.ts, m.conv_id, c.title, c.kind, m.is_from_me, p.display_name, "
        "m.text, m.attachment_kinds FROM messages m JOIN conversations c USING (conv_id) "
        "LEFT JOIN people p ON p.person_id = m.sender_id "
        f"WHERE m.msg_id IN ({','.join('?' * len(ids))}) ORDER BY m.conv_id, m.ts, m.msg_id",
        ids,
    ).fetchall()

    captions = caption_texts(app, caption_source, [row[1] for row in rows]) if caption_source else {}

    # Split each conversation's messages into excerpts wherever there is a long silence.
    blocks: list[list[_ContextMessage]] = []
    for row in rows:
        body = " ".join(part for part in ((row[8] or "").strip(), attachment_text(row[9], captions.get(row[1])))
                        if part)
        if not body:
            continue
        title = row[4] if row[5] == "direct" else f"group chat {row[4]}"
        message = _ContextMessage(
            row[0], row[1], row[2], row[3], title, my_name if row[6] else (row[7] or "Unknown"), body
        )
        previous = blocks[-1][-1] if blocks else None
        if previous and previous.conv_id == message.conv_id and message.ts - previous.ts <= _BLOCK_GAP_SECONDS:
            blocks[-1].append(message)
        else:
            blocks.append([message])
    blocks.sort(key=lambda block: min(first_rank[m.msg_id] for m in block))  # most relevant excerpt first

    lines: list[str] = []
    numbered: dict[int, _ContextMessage] = {}
    for block in blocks:
        day = datetime.fromtimestamp(block[0].ts, tz).strftime("%A, %B %-d, %Y")
        lines.append(f"--- {block[0].conversation} — {day} ---")
        for message in block:
            number = len(numbered) + 1
            numbered[number] = message
            clock = datetime.fromtimestamp(message.ts, tz).strftime("%-I:%M %p")
            lines.append(f"[{number}] {clock} {message.sender}: {message.body}")
        lines.append("")
    return "\n".join(lines).strip(), numbered


def answer_question(
    result: SearchResult,
    *,
    app: sqlite3.Connection,
    store: IndexStore,
    generator: Generator,
    tz: ZoneInfo,
    my_name: str = "Me",
    max_context_chars: int = 9000,
    min_vector_score: float = 0.0,
    now: datetime | None = None,
) -> Answer:
    """Generate a cited answer for an already-retrieved `result`."""
    not_found = Answer(result.question, "not_found", NOT_FOUND_TEXT, hits=result.hits,
                       best_vector_score=result.best_vector_score)
    if not result.hits:
        return not_found
    # Cheap abstention: nothing matched a keyword and nothing is semantically close.
    if (
        min_vector_score > 0
        and result.keyword_matches == 0
        and (result.best_vector_score or 0.0) < min_vector_score
    ):
        return not_found

    context, numbered = build_context(
        app, store, result.hits, tz=tz, my_name=my_name, max_chars=max_context_chars
    )
    if not numbered:
        return not_found
    not_found.context_messages = len(numbered)

    today = (now or datetime.now(tz)).strftime("%A, %B %-d, %Y")
    prompt = f"Today is {today}.\n\nExcerpts:\n\n{context}\n\nQuestion: {result.question}"
    reply = generate_json(generator, prompt, _SCHEMA, system=_SYSTEM_V1.format(me=my_name))

    text = str(reply.get("answer", "")).strip()
    if not reply.get("found") or not text:
        return not_found

    citations: list[Citation] = []
    seen: set[int] = set()
    for number in reply.get("citations", []):
        message = numbered.get(number) if isinstance(number, int) else None
        if message is None or message.msg_id in seen:
            continue  # the model cited something that is not in the context: drop it
        seen.add(message.msg_id)
        citations.append(Citation(
            msg_id=message.msg_id,
            guid=message.guid,
            ts=message.ts,
            when=datetime.fromtimestamp(message.ts, tz).strftime("%a %b %-d, %Y %-I:%M %p"),
            sender=message.sender,
            conversation=message.conversation,
            text=message.body,
        ))
    citations.sort(key=lambda c: c.ts)
    return Answer(
        question=result.question,
        status="answered" if citations else "answered_uncited",
        text=text,
        citations=citations,
        hits=result.hits,
        context_messages=len(numbered),
        best_vector_score=result.best_vector_score,
    )
