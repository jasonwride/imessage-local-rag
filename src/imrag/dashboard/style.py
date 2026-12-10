"""Explore, Style: how you and the people you text actually type.

Message length, bursts (several messages in a row), questions, links, long texts,
photos, videos and voice messages: for you and everyone else per year, and for
you and each person in your bigger one-on-one conversations. Both halves of the
tab live here: `build_style` fills dash_style (called by build_dashboard) and
`router` serves it. No model is needed.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from imrag.dashboard.deps import Db
from imrag.dashboard.explore import require_built
from imrag.dashboard.explore_build import NEW_CONVERSATION_GAP_S, YearOf

PERSON_MIN_MESSAGES = 200  # smaller one-on-one conversations say too little about someone's style
LONG_TEXT_CHARS = 200
COUNTERS = ("messages", "texts", "chars", "turns", "questions", "links", "long_texts", "photos", "videos", "voice")


def build_style(conn: sqlite3.Connection, tz: ZoneInfo) -> dict[str, int]:
    """Fill dash_style. Returns how many years and people it covers."""
    year_of = YearOf(tz)
    direct = {conv_id for (conv_id,) in conn.execute("SELECT conv_id FROM conversations WHERE kind = 'direct'")}
    counts: dict[tuple[str, str, str], list[int]] = defaultdict(lambda: [0] * len(COUNTERS))
    previous: tuple[int, int, int] | None = None  # (conv_id, ts, is_from_me) of the message before
    for conv_id, ts, is_from_me, text, kinds in conn.execute(
        "SELECT conv_id, ts, is_from_me, text, attachment_kinds FROM messages "
        "WHERE kind IN ('text', 'attachment') ORDER BY conv_id, ts, msg_id"
    ):
        side = "me" if is_from_me else "them"
        new_turn = (previous is None or previous[0] != conv_id or previous[2] != is_from_me
                    or ts - previous[1] >= NEW_CONVERSATION_GAP_S)
        previous = (conv_id, ts, is_from_me)
        row = message_counts(text, kinds, new_turn)
        buckets = [("year", year_of(ts), side)]
        if conv_id in direct:
            buckets.append(("person", str(conv_id), side))
        for bucket in buckets:
            totals = counts[bucket]
            for i, value in enumerate(row):
                totals[i] += value

    # Keep only people whose conversation is big enough (both sides together).
    size: dict[str, int] = defaultdict(int)
    for (scope, key, _), totals in counts.items():
        if scope == "person":
            size[key] += totals[0]
    kept = [(scope, key, side, *totals) for (scope, key, side), totals in sorted(counts.items())
            if scope == "year" or size[key] >= PERSON_MIN_MESSAGES]
    conn.executemany(f"INSERT INTO dash_style VALUES (?, ?, ?, {', '.join('?' * len(COUNTERS))})", kept)
    return {"years": sum(1 for r in kept if r[0] == "year" and r[2] == "me"),
            "people": len({r[1] for r in kept if r[0] == "person"})}


def message_counts(text: str | None, kinds: str | None, new_turn: bool) -> list[int]:
    """One message's contribution to each counter, in COUNTERS order."""
    text = (text or "").strip()
    attachments = kinds.split(",") if kinds else []
    return [
        1, 1 if text else 0, len(text), 1 if new_turn else 0,
        1 if "?" in text else 0,
        1 if ("http://" in text or "https://" in text or "www." in text) else 0,
        1 if len(text) >= LONG_TEXT_CHARS else 0,
        attachments.count("image"), attachments.count("video"), attachments.count("audio"),
    ]


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
router = APIRouter(prefix="/api/explore", tags=["explore"])
Kind = Literal["direct", "group"]


class StyleSide(BaseModel):
    messages: int
    avg_chars: float = Field(description="Average characters per message with text")
    per_turn: float = Field(description="Messages in a row, on average, before the other side answers")
    question_share: float = Field(description="Share of texts with a question mark")
    link_share: float = Field(description="Share of texts with a link")
    long_share: float = Field(description="Share of texts of 200+ characters")
    photos: int
    videos: int
    voice: int


class StyleYear(BaseModel):
    year: str
    me: StyleSide
    them: StyleSide = Field(description="Everyone's messages to you that year")


class StylePerson(BaseModel):
    conv_id: int
    title: str
    kind: Kind
    me: StyleSide = Field(description="Your messages to them")
    them: StyleSide


class Style(BaseModel):
    years: list[StyleYear]
    people: list[StylePerson] = Field(description="One-on-one conversations with 200+ messages, biggest first")


def side_from(row: sqlite3.Row | None) -> StyleSide:
    if row is None:
        return StyleSide(messages=0, avg_chars=0, per_turn=0, question_share=0, link_share=0, long_share=0,
                         photos=0, videos=0, voice=0)
    texts = row["texts"] or 1
    return StyleSide(
        messages=row["messages"], avg_chars=round(row["chars"] / texts, 1),
        per_turn=round(row["messages"] / (row["turns"] or 1), 2),
        question_share=round(row["questions"] / texts, 4), link_share=round(row["links"] / texts, 4),
        long_share=round(row["long_texts"] / texts, 4),
        photos=row["photos"], videos=row["videos"], voice=row["voice"],
    )


@router.get("/style", response_model=Style)
def style(conn: Db, people: Annotated[int, Query(ge=1, le=500)] = 100) -> Style:
    """How you and the people you text type: length, bursts, questions, links, photos and voice notes."""
    require_built(conn)
    rows: dict[tuple[str, str, str], sqlite3.Row] = {
        (r["scope"], r["key"], r["side"]): r for r in conn.execute("SELECT * FROM dash_style")}
    years = sorted({key for scope, key, _ in rows if scope == "year"})
    titles = {str(r["conv_id"]): r for r in conn.execute("SELECT conv_id, title, kind, messages FROM dash_conversations")}
    keys = sorted({key for scope, key, _ in rows if scope == "person" and key in titles},
                  key=lambda k: (-titles[k]["messages"], int(k)))[:people]
    return Style(
        years=[StyleYear(year=y, me=side_from(rows.get(("year", y, "me"))), them=side_from(rows.get(("year", y, "them"))))
               for y in years],
        people=[StylePerson(conv_id=int(k), title=titles[k]["title"], kind=titles[k]["kind"],
                            me=side_from(rows.get(("person", k, "me"))), them=side_from(rows.get(("person", k, "them"))))
                for k in keys],
    )
