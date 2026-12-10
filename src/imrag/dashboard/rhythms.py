"""Explore, Rhythms: when you text, long silences and how they ended, and marathon conversations.

Both halves of the tab live here: `build_rhythms` fills the tables (called by
build_dashboard) and `router` serves them. No model is needed.

Definitions (also on the screen and in HANDOFF.md):
- A "night" runs until 5 am, so a text at 1 am is part of the evening before.
- Your first and last text of a day only count on days you sent at least 3 messages.
- A silence is 30+ days with no message in a one-on-one conversation that has at least
  100 messages. Whoever sends the next message "broke" it.
- A marathon is a run of messages with no pause of 20 minutes or more.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from imrag.dashboard.deps import Db
from imrag.dashboard.explore import require_built
from imrag.dashboard.stats import percentile

DAY_STARTS_HOUR = 5  # a "night" runs until 5 am
MIN_SENT_FOR_DAY = 3  # days with fewer of your messages don't say much about your first and last text
SILENCE_DAYS = 30
SILENCE_MIN_MESSAGES = 100  # only conversations big enough for a silence to mean something
WEEK_S = 7 * 86400
MARATHON_PAUSE_S = 20 * 60
MARATHONS_KEPT = 20  # per conversation

Row = tuple[int, int, int]  # (conv_id, ts, is_from_me)


def load_messages(conn: sqlite3.Connection) -> list[Row]:
    """Every text and attachment message, by conversation and time."""
    return conn.execute(
        "SELECT conv_id, ts, is_from_me FROM messages WHERE kind IN ('text', 'attachment') "
        "ORDER BY conv_id, ts, msg_id"
    ).fetchall()


def build_rhythms(conn: sqlite3.Connection, tz: ZoneInfo) -> dict[str, int]:
    """Fill dash_rhythm_hours, dash_rhythm_years, dash_silences and dash_marathons."""
    rows = load_messages(conn)
    hours: dict[tuple[str, int], list[int]] = defaultdict(lambda: [0, 0])
    # (year, night) -> minutes after 5 am of each of your messages that night
    my_nights: dict[tuple[str, str], list[int]] = defaultdict(list)
    for _, ts, is_from_me in rows:
        local = datetime.fromtimestamp(ts, tz)
        hours[(str(local.year), local.hour)][0 if is_from_me else 1] += 1
        if is_from_me:
            day, minute = night_of(local)
            my_nights[(day[:4], day)].append(minute)
    conn.executemany("INSERT INTO dash_rhythm_hours VALUES (?, ?, ?, ?)",
                     [(year, hour, sent, received) for (year, hour), (sent, received) in sorted(hours.items())])

    years = sorted({year for year, _ in hours})
    for year in years:
        nights = [sorted(minutes) for (y, _), minutes in my_nights.items() if y == year and len(minutes) >= MIN_SENT_FOR_DAY]
        sent = sum(hours[(year, hour)][0] for hour in range(24))
        if not nights or not sent:
            continue
        firsts = sorted(m[0] for m in nights)
        lasts = sorted(m[-1] for m in nights)
        conn.execute(
            "INSERT INTO dash_rhythm_years VALUES (?, ?, ?, ?, ?, ?, ?)",
            (year, len(nights), percentile(firsts, 0.5), percentile(lasts, 0.5),
             sum(hours[(year, hour)][0] for hour in range(0, DAY_STARTS_HOUR)),
             sum(hours[(year, hour)][0] for hour in range(DAY_STARTS_HOUR, 8)), sent),
        )

    silences = find_silences(conn, rows)
    marathons = find_marathons(rows)
    conn.executemany("INSERT INTO dash_marathons VALUES (?, ?, ?, ?, ?)", marathons)
    return {"years": len(years), "silences": silences, "marathons": len(marathons)}


def night_of(local: datetime) -> tuple[str, int]:
    """(the day this moment belongs to, minutes since 5 am that day). 1 am Sunday -> (Saturday, 1200)."""
    shifted = local - timedelta(hours=DAY_STARTS_HOUR)
    return shifted.date().isoformat(), shifted.hour * 60 + shifted.minute


def by_conversation(rows: list[Row]) -> list[tuple[int, list[Row]]]:
    """Split rows (sorted by conversation) into one list per conversation."""
    groups: list[tuple[int, list[Row]]] = []
    for row in rows:
        if not groups or groups[-1][0] != row[0]:
            groups.append((row[0], []))
        groups[-1][1].append(row)
    return groups


def find_silences(conn: sqlite3.Connection, rows: list[Row]) -> int:
    """Store every 30+ day gap in a big one-on-one conversation. Returns how many there were."""
    direct = {conv_id for (conv_id,) in conn.execute("SELECT conv_id FROM conversations WHERE kind = 'direct'")}
    found = []
    for conv_id, messages in by_conversation(rows):
        if conv_id not in direct or len(messages) < SILENCE_MIN_MESSAGES:
            continue
        times = [ts for _, ts, _ in messages]
        for i in range(1, len(messages)):
            if times[i] - times[i - 1] >= SILENCE_DAYS * 86400:
                week_after = sum(1 for t in times[i:i + 2000] if t < times[i] + WEEK_S)
                found.append((conv_id, times[i - 1], times[i], messages[i][2], week_after))
    conn.executemany("INSERT INTO dash_silences VALUES (?, ?, ?, ?, ?)", found)
    return len(found)


def find_marathons(rows: list[Row]) -> list[tuple[int, int, int, int, int]]:
    """Each conversation's MARATHONS_KEPT longest runs (by messages) with no 20-minute pause."""
    kept = []
    for conv_id, messages in by_conversation(rows):
        runs = []
        start = 0
        for i in range(1, len(messages) + 1):
            if i == len(messages) or messages[i][1] - messages[i - 1][1] >= MARATHON_PAUSE_S:
                run = messages[start:i]
                if len(run) >= 2:
                    runs.append((conv_id, run[0][1], run[-1][1], len(run), sum(r[2] for r in run)))
                start = i
        runs.sort(key=lambda r: (-r[3], r[1]))
        kept += runs[:MARATHONS_KEPT]
    return kept


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
router = APIRouter(prefix="/api/explore", tags=["explore"])
Kind = Literal["direct", "group"]


class RhythmYear(BaseModel):
    year: str
    sent: list[int] = Field(description="Your messages by hour of the day, 0 to 23")
    received: list[int] = Field(description="Messages to you by hour of the day")
    days: int = Field(description="Days with 3+ of your messages (the ones first/last are measured on)")
    first_min: int | None = Field(description="Typical (median) time of your first text, in minutes after 5 am")
    last_min: int | None = Field(description="Typical time of your last text, in minutes after 5 am (over 1140 is after midnight)")
    late_share: float = Field(description="Share of your messages sent from midnight to 4:59 am")
    early_share: float = Field(description="Share of your messages sent from 5 to 7:59 am")


class Silence(BaseModel):
    conv_id: int
    title: str
    kind: Kind
    start_ts: int = Field(description="The last message before the silence")
    end_ts: int = Field(description="The message that broke it")
    days: int
    broken_by_me: bool
    week_after: int = Field(description="Messages in the week after it broke")


class Marathon(BaseModel):
    conv_id: int
    title: str
    kind: Kind
    start_ts: int
    end_ts: int
    messages: int
    mine: int


class Rhythms(BaseModel):
    years: list[RhythmYear]
    silences: list[Silence] = Field(description="The longest silences, longest first")
    silence_count: int = Field(description="All silences of 30+ days")
    silences_broken_by_me: int
    marathons: list[Marathon] = Field(description="Most messages with no 20-minute pause, most first")


@router.get("/rhythms", response_model=Rhythms)
def rhythms(
    conn: Db,
    limit: Annotated[int, Query(ge=1, le=MARATHONS_KEPT)] = 15,
    conv_id: Annotated[int | None, Query(description="Only silences and marathons with this conversation")] = None,
) -> Rhythms:
    """When you text, by year; your longest silences and how they ended; your marathon conversations."""
    require_built(conn)
    hours: dict[str, tuple[list[int], list[int]]] = {}
    for year, hour, sent, received in conn.execute("SELECT * FROM dash_rhythm_hours"):
        hours.setdefault(year, ([0] * 24, [0] * 24))
        hours[year][0][hour] = sent
        hours[year][1][hour] = received
    stats = {row["year"]: row for row in conn.execute("SELECT * FROM dash_rhythm_years")}
    years = []
    for year in sorted(hours):
        row = stats.get(year)
        sent = sum(hours[year][0]) or 1
        years.append(RhythmYear(
            year=year, sent=hours[year][0], received=hours[year][1],
            days=row["days"] if row else 0,
            first_min=row["first_min"] if row else None, last_min=row["last_min"] if row else None,
            late_share=round(sum(hours[year][0][:DAY_STARTS_HOUR]) / sent, 4),
            early_share=round(sum(hours[year][0][DAY_STARTS_HOUR:8]) / sent, 4),
        ))

    where, params = ("WHERE s.conv_id = ?", [conv_id]) if conv_id is not None else ("", [])
    silences = [Silence(**dict(row), days=(row["end_ts"] - row["start_ts"]) // 86400) for row in conn.execute(
        "SELECT s.conv_id, c.title, c.kind, s.start_ts, s.end_ts, s.broken_by_me, s.week_after FROM dash_silences s "
        f"JOIN dash_conversations c USING (conv_id) {where} ORDER BY s.end_ts - s.start_ts DESC, s.start_ts LIMIT ?",
        [*params, limit])]
    count, mine = conn.execute(
        f"SELECT COUNT(*), COALESCE(SUM(broken_by_me), 0) FROM dash_silences s {where}", params).fetchone()
    marathons = [Marathon(**dict(row)) for row in conn.execute(
        "SELECT s.conv_id, c.title, c.kind, s.start_ts, s.end_ts, s.messages, s.mine FROM dash_marathons s "
        f"JOIN dash_conversations c USING (conv_id) {where} ORDER BY s.messages DESC, s.start_ts LIMIT ?",
        [*params, limit])]
    return Rhythms(years=years, silences=silences, silence_count=count, silences_broken_by_me=mine,
                   marathons=marathons)
