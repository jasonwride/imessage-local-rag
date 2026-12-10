"""Chunking tests: windows respect time gaps and speaker turns, and lose nothing."""

from __future__ import annotations

import json
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from imrag.chunking import chunk_all
from imrag.chunking.render import (
    ChunkMessage,
    Conversation,
    attachment_text,
    header,
    short_names,
)
from imrag.chunking.strategies import (
    gap_window,
    per_message,
    split_sessions,
    split_turns,
    turn_sliding,
)
from imrag.config import Config
from imrag.db import open_app_db
from imrag.fixture import FixtureResult

UTC = ZoneInfo("UTC")
CONV = Conversation(conv_id=1, kind="direct", title="Maya Patel", members=("Maya Patel",))
T0 = 1_709_661_600  # Tuesday, March 5, 2024 18:00 UTC


def msg(i: int, speaker: str, body: str, minutes: float) -> ChunkMessage:
    return ChunkMessage(i, f"guid-{i}", int(T0 + minutes * 60), speaker == "Me", speaker, body)


def conversation(n: int, *, body: str = "hello there", gap_after: dict[int, int] | None = None) -> list[ChunkMessage]:
    """n alternating messages one minute apart, with optional extra gaps (minutes) after index i."""
    out, minutes = [], 0.0
    for i in range(n):
        out.append(msg(i, "Me" if i % 2 == 0 else "Maya", f"{body} {i}", minutes))
        minutes += 1 + (gap_after or {}).get(i, 0)
    return out


# --- building blocks ------------------------------------------------------------
def test_sessions_split_only_on_long_silence() -> None:
    messages = conversation(6, gap_after={2: 200})
    sessions = list(split_sessions(messages, 90 * 60))
    assert [len(s) for s in sessions] == [3, 3]


def test_short_sessions_can_continue_across_a_silence() -> None:
    # Three tiny exchanges, hours apart, then a full day of silence before the last message.
    messages = conversation(7, body="ok", gap_after={1: 200, 3: 200, 5: 2000})
    assert [len(s) for s in split_sessions(messages, 90 * 60)] == [2, 2, 2, 1]
    merged = list(split_sessions(messages, 90 * 60, min_chars=40))
    assert [len(s) for s in merged] == [6, 1]  # the short ones joined; the 24h limit still splits
    # A session that is already long enough is left alone.
    long = conversation(6, body="a message with a reasonable amount of text in it", gap_after={2: 200})
    assert [len(s) for s in split_sessions(long, 90 * 60, min_chars=40)] == [3, 3]


def test_turns_group_consecutive_speaker() -> None:
    messages = [msg(0, "Me", "a", 0), msg(1, "Me", "b", 1), msg(2, "Maya", "c", 2), msg(3, "Me", "d", 3)]
    assert [[m.msg_id for m in turn] for turn in split_turns(messages)] == [[0, 1], [2], [3]]


def test_header_and_attachment_text() -> None:
    assert header(CONV, T0, UTC) == "Chat with Maya Patel — Tuesday, March 5, 2024"
    group = Conversation(2, "group", "Trip Crew", ("Diego Alvarez", "Taylor Reed"))
    assert header(group, T0, UTC) == "Group chat: Trip Crew (Diego Alvarez, Taylor Reed) — Tuesday, March 5, 2024"
    # The same instant is the previous evening in Los Angeles: dates follow the configured zone.
    assert "March 5" in header(CONV, T0 + 9 * 3600, ZoneInfo("America/Los_Angeles"))
    assert "March 6" in header(CONV, T0 + 9 * 3600, UTC)
    assert attachment_text("image,image,video") == "[2 photos] [video]"
    assert attachment_text("pdf") == "[PDF]"
    assert attachment_text(None) == ""


def test_short_names_fall_back_to_full_name_on_clash() -> None:
    names = ["Sam Rivera", "Sam Okafor", "Maya Patel", "+15550100177"]
    resolved = {"Sam Rivera": True, "Sam Okafor": True, "Maya Patel": True, "+15550100177": False}
    assert short_names(names, resolved) == {
        "Sam Rivera": "Sam Rivera", "Sam Okafor": "Sam Okafor", "Maya Patel": "Maya",
        "+15550100177": "+15550100177",
    }


# --- gap_window -----------------------------------------------------------------
def test_gap_window_respects_gaps_size_and_overlap() -> None:
    messages = conversation(40, body="this is a reasonably sized message number", gap_after={19: 300})
    params = {"gap_minutes": 90, "max_chars": 400, "overlap_turns": 2, "header": True}
    chunks = list(gap_window(CONV, messages, UTC, params))

    covered = {i for c in chunks for i in c.msg_ids}
    assert covered == set(range(40))  # nothing lost
    for chunk in chunks:
        ids = list(chunk.msg_ids)
        assert ids == sorted(ids)
        assert not (ids[0] <= 19 < ids[-1])  # no window straddles the long silence
        body = chunk.text.split("\n", 1)[1]
        assert len(body) <= 400
        assert chunk.text.startswith("Chat with Maya Patel — ")
        assert chunk.start_ts == messages[ids[0]].ts and chunk.end_ts == messages[ids[-1]].ts

    # Consecutive windows inside a session share exactly the two overlap turns.
    first_session = [c for c in chunks if c.msg_ids[-1] <= 19]
    assert len(first_session) > 1
    for previous, current in zip(first_session, first_session[1:], strict=False):
        assert previous.msg_ids[-2:] == current.msg_ids[:2]
    # ...but never across the silence.
    second_session_start = next(c for c in chunks if c.msg_ids[0] > 19)
    assert second_session_start.msg_ids[0] == 20


def test_gap_window_never_splits_a_message_and_handles_oversized_ones() -> None:
    messages = [msg(0, "Me", "short", 0), msg(1, "Maya", "x" * 5000, 1), msg(2, "Me", "after", 2)]
    chunks = list(gap_window(CONV, messages, UTC, {"max_chars": 300, "overlap_turns": 1}))
    assert {i for c in chunks for i in c.msg_ids} == {0, 1, 2}
    oversized = [c for c in chunks if 1 in c.msg_ids]
    assert all("x" * 5000 in c.text for c in oversized)  # the long message is kept whole


def test_gap_window_is_deterministic_and_keys_are_unique() -> None:
    messages = conversation(60, gap_after={10: 500, 30: 500})
    params = {"max_chars": 300}
    first = [c.key for c in gap_window(CONV, messages, UTC, params)]
    second = [c.key for c in gap_window(CONV, messages, UTC, params)]
    assert first == second
    assert len(first) == len(set(first))


def test_appending_messages_only_changes_the_tail() -> None:
    """Incremental indexing relies on this: old windows keep their identity."""
    messages = conversation(60, gap_after={10: 500, 30: 500, 50: 500})
    params = {"max_chars": 300}
    before = {c.key for c in gap_window(CONV, messages[:45], UTC, params)}
    after = {c.key for c in gap_window(CONV, messages, UTC, params)}
    changed = before - after
    assert len(changed) <= 1  # at most the window that was still open
    assert len(after - before) >= 1


# --- other strategies -----------------------------------------------------------
def test_turn_sliding_windows() -> None:
    messages = conversation(20)
    chunks = list(turn_sliding(CONV, messages, UTC, {"window_turns": 8, "stride_turns": 4, "gap_minutes": 360}))
    assert [c.msg_ids[0] for c in chunks] == [0, 4, 8, 12]
    assert all(len(c.msg_ids) <= 8 for c in chunks)
    assert {i for c in chunks for i in c.msg_ids} == set(range(20))


def test_per_message_baseline() -> None:
    messages = conversation(5)
    chunks = list(per_message(CONV, messages, UTC, {"header": False}))
    assert [c.text for c in chunks] == [f"{m.speaker}: {m.body}" for m in messages]


# --- on the ingested fixture ----------------------------------------------------
@pytest.mark.parametrize("strategy", ["gap_window", "turn_sliding", "per_message"])
def test_chunks_cover_all_text_and_only_text(cfg: Config, fixture_small: FixtureResult, strategy: str) -> None:
    conn = open_app_db(cfg.paths.app_db)
    settings, chunks = chunk_all(conn, cfg.with_overrides({"chunking": {"strategy": strategy}}))
    chunks = list(chunks)
    assert settings.strategy == strategy and settings.timezone == "UTC"

    chunked = {guid for c in chunks for guid in c.guids}
    expected = {
        row[0] for row in conn.execute("SELECT guid FROM messages WHERE kind IN ('text', 'attachment')")
    }
    assert chunked == expected  # system events, stickers, unsent and empty rows are not indexed

    text = "\n".join(c.text for c in chunks)
    assert "Loved “" not in text and "Removed a reaction" not in text  # tapback rows are not content
    assert "(👍 " in text or "(❤️ " in text  # ...but appear as annotations on their target
    assert "[photo]" in text

    # Every piece of eval evidence is retrievable.
    items: list[dict[str, Any]] = [json.loads(line) for line in fixture_small.eval_path.read_text().splitlines()]
    evidence = {guid for item in items for guid in item["evidence_guids"]}
    assert evidence and evidence <= chunked
    conn.close()


def test_chunker_id_tracks_settings(cfg: Config) -> None:
    conn = open_app_db(cfg.paths.app_db)

    def chunker_id(overrides: dict[str, Any]) -> str:
        settings, _ = chunk_all(conn, cfg.with_overrides({"chunking": overrides}))
        return settings.chunker_id

    base = chunker_id({})
    assert base == chunker_id({}) and base.startswith("gap_window-")
    assert chunker_id({"gap_window": {"max_chars": 800}}) != base
    assert chunker_id({"reactions": False}) != base
    assert chunker_id({"timezone": "America/Denver"}) != base
    assert chunker_id({"strategy": "turn_sliding"}).startswith("turn_sliding-")
    # Parameters of a strategy that is not selected do not affect the id.
    assert chunker_id({"turn_sliding": {"window_turns": 3}}) == base
    conn.close()
