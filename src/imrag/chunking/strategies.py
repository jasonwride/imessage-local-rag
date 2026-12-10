"""Chunking strategies: how a conversation is cut into retrievable windows.

All strategies work on *speaker turns* (consecutive messages from one
person) and never split a message. A long silence always ends a window,
because what was said hours later is usually a different conversation.

  gap_window    sessions split on silence, then packed into windows of about
                `max_chars`, each new window repeating the last few turns
  turn_sliding  a fixed-size window of turns that slides by `stride_turns`
  per_message   one chunk per message (a baseline for the eval, not a contender)
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

from imrag.chunking.render import ChunkMessage, Conversation, header

Turn = list[ChunkMessage]


@dataclass(frozen=True)
class Chunk:
    conv_id: int
    start_ts: int
    end_ts: int
    msg_ids: tuple[int, ...]
    guids: tuple[str, ...]
    text: str

    @property
    def text_hash(self) -> str:
        return hashlib.sha1(self.text.encode("utf-8")).hexdigest()

    @property
    def key(self) -> str:
        """Identity of a chunk: where it sits and exactly what it says."""
        return f"{self.conv_id}:{self.msg_ids[0]}:{self.msg_ids[-1]}:{self.text_hash}"


def split_sessions(
    messages: Sequence[ChunkMessage],
    gap_seconds: int,
    *,
    min_chars: int = 0,
    max_gap_seconds: int = 24 * 3600,
) -> Iterator[list[ChunkMessage]]:
    """Split on any silence longer than `gap_seconds`.

    With `min_chars` > 0, a session that is still shorter than that keeps
    going across the silence (up to `max_gap_seconds`), so a stray "ok" hours
    later joins what came before instead of becoming a window of its own.
    """
    session: list[ChunkMessage] = []
    size = 0
    for message in messages:
        if session:
            gap = message.ts - session[-1].ts
            if gap > max_gap_seconds or (gap > gap_seconds and size >= min_chars):
                yield session
                session, size = [], 0
        session.append(message)
        size += len(message.body)
    if session:
        yield session


def split_turns(session: Sequence[ChunkMessage]) -> list[Turn]:
    """Group consecutive messages from the same speaker."""
    turns: list[Turn] = []
    for message in session:
        if turns and turns[-1][-1].speaker == message.speaker:
            turns[-1].append(message)
        else:
            turns.append([message])
    return turns


def _turn_chars(turn: Turn) -> int:
    return sum(len(m.speaker) + 2 + len(m.body) + 1 for m in turn)


def _make_chunk(conv: Conversation, turns: Sequence[Turn], tz: ZoneInfo, with_header: bool) -> Chunk:
    messages = [message for turn in turns for message in turn]
    lines = [f"{m.speaker}: {m.body}" for m in messages]
    if with_header:
        lines.insert(0, header(conv, messages[0].ts, tz))
    return Chunk(
        conv_id=conv.conv_id,
        start_ts=messages[0].ts,
        end_ts=messages[-1].ts,
        msg_ids=tuple(m.msg_id for m in messages),
        guids=tuple(m.guid for m in messages),
        text="\n".join(lines),
    )


def gap_window(
    conv: Conversation, messages: Sequence[ChunkMessage], tz: ZoneInfo, params: dict[str, Any]
) -> Iterator[Chunk]:
    gap = int(params.get("gap_minutes", 90)) * 60
    max_chars = int(params.get("max_chars", 1200))
    overlap = int(params.get("overlap_turns", 2))
    with_header = bool(params.get("header", True))

    min_session = int(params.get("min_session_chars", 0))
    for session in split_sessions(messages, gap, min_chars=min_session):
        # A turn that is longer than a whole window is broken into its messages.
        turns: list[Turn] = []
        for turn in split_turns(session):
            if _turn_chars(turn) > max_chars and len(turn) > 1:
                turns.extend([message] for message in turn)
            else:
                turns.append(turn)

        window: list[Turn] = []
        size = 0
        fresh = 0  # turns in `window` that are not overlap carried from the previous window
        for turn in turns:
            turn_size = _turn_chars(turn)
            if fresh and size + turn_size > max_chars:
                yield _make_chunk(conv, window, tz, with_header)
                window = window[-overlap:] if overlap else []
                # Overlap is context, not content: drop it if it would crowd out the new turn.
                while window and sum(map(_turn_chars, window)) + turn_size > max_chars:
                    window.pop(0)
                size = sum(map(_turn_chars, window))
                fresh = 0
            window.append(turn)
            size += turn_size
            fresh += 1
        if fresh:
            yield _make_chunk(conv, window, tz, with_header)


def turn_sliding(
    conv: Conversation, messages: Sequence[ChunkMessage], tz: ZoneInfo, params: dict[str, Any]
) -> Iterator[Chunk]:
    gap = int(params.get("gap_minutes", 360)) * 60
    size = max(1, int(params.get("window_turns", 8)))
    stride = max(1, int(params.get("stride_turns", 4)))
    with_header = bool(params.get("header", True))

    for session in split_sessions(messages, gap):
        turns = split_turns(session)
        start = 0
        while True:
            yield _make_chunk(conv, turns[start : start + size], tz, with_header)
            if start + size >= len(turns):
                break
            start += stride


def per_message(
    conv: Conversation, messages: Sequence[ChunkMessage], tz: ZoneInfo, params: dict[str, Any]
) -> Iterator[Chunk]:
    with_header = bool(params.get("header", True))
    for message in messages:
        yield _make_chunk(conv, [[message]], tz, with_header)


Strategy = Callable[[Conversation, Sequence[ChunkMessage], ZoneInfo, dict[str, Any]], Iterator[Chunk]]

STRATEGIES: dict[str, Strategy] = {
    "gap_window": gap_window,
    "turn_sliding": turn_sliding,
    "per_message": per_message,
}
