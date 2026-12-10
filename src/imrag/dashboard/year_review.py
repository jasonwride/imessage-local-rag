"""Explore, Year in review: one year of your texting on one page.

Gathers what the other tables already hold for one year (activity, people, rhythm,
style, words, topics, summaries) into one response; it has no table of its own.
Everything is a short SQL query, so it is computed per request.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from imrag.dashboard.deps import Db
from imrag.dashboard.explore import display_timezone, require_built
from imrag.dashboard.rhythms import Marathon
from imrag.dashboard.style import StyleSide, side_from

TOP_PEOPLE = 5
NEW_PEOPLE = 5
MOMENTS = 6

router = APIRouter(prefix="/api/explore", tags=["explore"])
Kind = Literal["direct", "group"]


class YearTotals(BaseModel):
    messages: int
    sent: int
    received: int
    active_days: int = Field(description="Days with at least one message")
    conversations: int = Field(description="Conversations with at least one message that year")


class YearPerson(BaseModel):
    conv_id: int
    title: str
    kind: Kind
    messages: int = Field(description="Messages with them that year")
    sent: int
    rank: int
    last_rank: int | None = Field(description="Their rank the year before (None: not in that year's list)")


class NewPerson(BaseModel):
    conv_id: int
    title: str
    kind: Kind
    first_ts: int = Field(description="Your first message together, ever")
    messages: int = Field(description="Messages with them that year")


class DayPerson(BaseModel):
    conv_id: int
    title: str
    kind: Kind
    messages: int


class BigDay(BaseModel):
    day: str
    messages: int
    people: list[DayPerson] = Field(description="Who it was with, most messages first (up to 3)")


class MonthCount(BaseModel):
    period: str
    messages: int


class Rhythm(BaseModel):
    first_min: int = Field(description="Typical time of your first text, minutes after 5 am")
    last_min: int = Field(description="Typical time of your last text, minutes after 5 am")
    late_share: float = Field(description="Share of your texts sent from midnight to 4:59 am")


class Moment(BaseModel):
    conv_id: int
    title: str
    period: str
    messages: int
    text: str = Field(description="The month summary's first highlight (or its first sentence)")
    tone: str


class YearReview(BaseModel):
    year: str
    years: list[str] = Field(description="Every year with messages, to pick from")
    totals: YearTotals
    previous: YearTotals | None = Field(description="The same totals for the year before, if any")
    people: list[YearPerson]
    new_people: list[NewPerson] = Field(description="Conversations whose very first message was this year, busiest first")
    biggest_day: BigDay | None
    months: list[MonthCount] = Field(description="Messages per month of this year")
    rhythm: Rhythm | None
    style: StyleSide | None = Field(description="Your own style that year (see /style)")
    my_starts: int = Field(description="Conversations you started after 6+ hours of silence (one-on-one)")
    their_starts: int
    words: list[str] = Field(description="Your most distinctive words that year")
    emoji: list[str] = Field(description="Your most distinctive emoji that year")
    topics: list[str] = Field(description="The topics that came up most that year (from summaries)")
    marathon: Marathon | None = Field(description="The year's longest run with no 20-minute pause")
    moments: list[Moment] = Field(description="Highlights from the top people's busiest months")


def totals_for(conn: sqlite3.Connection, year: str) -> YearTotals | None:
    row = conn.execute(
        "SELECT SUM(sent + received), SUM(sent), SUM(received), COUNT(DISTINCT day), COUNT(DISTINCT conv_id) "
        "FROM dash_daily WHERE substr(day, 1, 4) = ? AND sent + received > 0", (year,)).fetchone()
    if not row[0]:
        return None
    return YearTotals(messages=row[0], sent=row[1], received=row[2], active_days=row[3], conversations=row[4])


def ranking(conn: sqlite3.Connection, year: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT d.conv_id, c.title, c.kind, SUM(d.sent + d.received) AS messages, SUM(d.sent) AS sent "
        "FROM dash_daily d JOIN dash_conversations c USING (conv_id) WHERE substr(d.day, 1, 4) = ? "
        "GROUP BY d.conv_id ORDER BY messages DESC, d.conv_id", (year,)).fetchall()


def first_highlight(row: sqlite3.Row) -> str:
    highlights = json.loads(row["highlights"] or "[]")
    if highlights:
        return str(highlights[0])
    summary = str(row["summary"])
    return summary.split(". ")[0].rstrip(".") + "."


@router.get("/year", response_model=YearReview)
def year_review(
    conn: Db,
    year: Annotated[str | None, Query(pattern=r"^\d{4}$", description="Default: the latest year")] = None,
) -> YearReview:
    """One year of your texting: totals against the year before, your people (and new ones), your
    biggest day and month, rhythm, style, words, topics, the longest marathon and highlights.

    **Returns words from messages and summary text** (words, topics, moments).
    """
    require_built(conn)
    years = [y for (y,) in conn.execute("SELECT DISTINCT substr(day, 1, 4) FROM dash_daily ORDER BY 1")]
    if not years:
        raise HTTPException(404, "No messages yet.")
    year = year or years[-1]
    totals = totals_for(conn, year)
    if totals is None:
        raise HTTPException(404, f"No messages in {year}.")
    previous_year = str(int(year) - 1)

    last_ranks = {row["conv_id"]: rank for rank, row in enumerate(ranking(conn, previous_year), start=1)}
    people = [YearPerson(conv_id=row["conv_id"], title=row["title"], kind=row["kind"], messages=row["messages"],
                         sent=row["sent"], rank=rank, last_rank=last_ranks.get(row["conv_id"]))
              for rank, row in enumerate(ranking(conn, year)[:TOP_PEOPLE], start=1)]

    tz = display_timezone(conn)
    start = int(datetime(int(year), 1, 1, tzinfo=tz).timestamp())
    end = int(datetime(int(year) + 1, 1, 1, tzinfo=tz).timestamp())
    new_people = [NewPerson(**dict(row)) for row in conn.execute(
        "SELECT c.conv_id, c.title, c.kind, c.first_ts, SUM(d.sent + d.received) AS messages "
        "FROM dash_conversations c JOIN dash_daily d USING (conv_id) "
        "WHERE c.first_ts >= ? AND c.first_ts < ? AND substr(d.day, 1, 4) = ? "
        "GROUP BY c.conv_id ORDER BY messages DESC, c.conv_id LIMIT ?", (start, end, year, NEW_PEOPLE))]

    biggest_day = None
    day = conn.execute("SELECT day, SUM(sent + received) AS n FROM dash_daily WHERE substr(day, 1, 4) = ? "
                       "GROUP BY day ORDER BY n DESC, day LIMIT 1", (year,)).fetchone()
    if day:
        biggest_day = BigDay(day=day["day"], messages=day["n"], people=[DayPerson(**dict(r)) for r in conn.execute(
            "SELECT d.conv_id, c.title, c.kind, d.sent + d.received AS messages FROM dash_daily d "
            "JOIN dash_conversations c USING (conv_id) WHERE d.day = ? ORDER BY messages DESC LIMIT 3", (day["day"],))])

    months = [MonthCount(period=p, messages=n) for p, n in conn.execute(
        "SELECT substr(day, 1, 7), SUM(sent + received) FROM dash_daily WHERE substr(day, 1, 4) = ? GROUP BY 1 ORDER BY 1",
        (year,))]
    r = conn.execute("SELECT * FROM dash_rhythm_years WHERE year = ?", (year,)).fetchone()
    rhythm = Rhythm(first_min=r["first_min"], last_min=r["last_min"],
                    late_share=round(r["late_sent"] / (r["sent"] or 1), 4)) if r else None
    style_row = conn.execute("SELECT * FROM dash_style WHERE scope = 'year' AND key = ? AND side = 'me'", (year,)).fetchone()
    my_starts, their_starts = conn.execute(
        "SELECT COALESCE(SUM(my_starts), 0), COALESCE(SUM(their_starts), 0) FROM dash_who_starts WHERE year = ?",
        (year,)).fetchone()

    def tokens(kind: str, n: int) -> list[str]:
        return [t for (t,) in conn.execute(
            "SELECT token FROM dash_words WHERE scope = 'year' AND key = ? AND kind = ? ORDER BY z DESC, token LIMIT ?",
            (year, kind, n))]

    topics = [t for (t,) in conn.execute(
        "SELECT topic FROM dash_topics WHERE substr(period, 1, 4) = ? GROUP BY topic "
        "ORDER BY SUM(messages) DESC, topic LIMIT 8", (year,))]
    m = conn.execute(
        "SELECT s.conv_id, c.title, c.kind, s.start_ts, s.end_ts, s.messages, s.mine FROM dash_marathons s "
        "JOIN dash_conversations c USING (conv_id) WHERE s.start_ts >= ? AND s.start_ts < ? "
        "ORDER BY s.messages DESC, s.start_ts LIMIT 1", (start, end)).fetchone()

    moments = []
    for person in people:
        row = conn.execute(
            "SELECT * FROM dash_month_summaries WHERE conv_id = ? AND substr(period, 1, 4) = ? "
            "ORDER BY messages DESC, period LIMIT 1", (person.conv_id, year)).fetchone()
        if row:
            moments.append(Moment(conv_id=person.conv_id, title=person.title, period=row["period"],
                                  messages=row["messages"], text=first_highlight(row), tone=row["tone"]))

    return YearReview(
        year=year, years=years, totals=totals, previous=totals_for(conn, previous_year), people=people,
        new_people=new_people, biggest_day=biggest_day, months=months, rhythm=rhythm,
        style=side_from(style_row) if style_row else None, my_starts=my_starts, their_starts=their_starts,
        words=tokens("word", 8), emoji=tokens("emoji", 5), topics=topics,
        marathon=Marathon(**dict(m)) if m else None, moments=moments[:MOMENTS],
    )
