"""Explore, Word trends: any word or phrase over time, who uses it with you, and who said it first.

Computed per request, with no table of its own: a LIKE scan of the messages narrows
the candidates (0.4 s for a common word on the real 515k messages), then a regular
expression keeps whole-word matches only, so "art" does not count "party".
A message counts once however many times it uses the word.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from datetime import datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from imrag.dashboard.deps import Db
from imrag.dashboard.explore import display_timezone, require_built

MAX_TERMS = 4
MAX_TERM_LENGTH = 40
TOP_PEOPLE = 8

router = APIRouter(prefix="/api/explore", tags=["explore"])
Kind = Literal["direct", "group"]


def split_terms(q: str) -> list[str]:
    """'lol, Haha ,lmao' -> ['lol', 'haha', 'lmao']: lowercased, curly apostrophes made straight, no repeats."""
    terms: list[str] = []
    for raw in q.split(","):
        term = " ".join(raw.replace("’", "'").lower().split())
        if term and term not in terms:
            terms.append(term)
    if not terms:
        raise HTTPException(422, "Give at least one word.")
    if len(terms) > MAX_TERMS or any(len(t) > MAX_TERM_LENGTH for t in terms):
        raise HTTPException(422, f"Up to {MAX_TERMS} words or phrases, each up to {MAX_TERM_LENGTH} characters.")
    return terms


def matcher(term: str) -> re.Pattern[str]:
    """Whole-word, case-insensitive match. Emoji and other non-word terms match anywhere."""
    pattern = re.escape(term).replace(r"\ ", r"\s+")
    if re.search(r"\w", term):
        pattern = rf"(?<!\w){pattern}(?!\w)"
    return re.compile(pattern, re.IGNORECASE)


def like_pattern(term: str) -> str:
    """A LIKE pattern that every match contains: the longest piece without an apostrophe or space.

    iPhones type curly apostrophes and the term has straight ones, so the apostrophe itself
    can't be in the LIKE. Wildcards in the term are escaped.
    """
    piece = max(re.split(r"['\s]+", term), key=len)
    return "%" + piece.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class TermPerson(BaseModel):
    conv_id: int
    title: str
    kind: Kind
    uses: int = Field(description="Messages with the word in this conversation")
    mine: int = Field(description="Of which you sent")


class FirstUse(BaseModel):
    ts: int
    conv_id: int
    title: str
    kind: Kind
    by_me: bool


class TermTrend(BaseModel):
    term: str
    total: int = Field(description="Messages containing it")
    mine: int = Field(description="Of which you sent")
    months: list[int] = Field(description="Messages containing it, per period in `periods`")
    people: list[TermPerson] = Field(description="Conversations where it comes up most")
    first: FirstUse | None = Field(description="The first message that used it (who and when; no text)")


class Suggestion(BaseModel):
    token: str
    year: str = Field(description="It is one of your most distinctive words of this year (Words tab)")


class WordTrend(BaseModel):
    periods: list[str] = Field(description="Every month from your first message to your last, 'YYYY-MM'")
    messages: list[int] = Field(description="All messages per period, to turn counts into rates")
    terms: list[TermTrend]


def all_periods(conn: sqlite3.Connection) -> tuple[list[str], list[int]]:
    """Every month with the number of messages in it, gaps filled with 0."""
    counts = dict(conn.execute("SELECT substr(day, 1, 7), SUM(sent + received) FROM dash_daily GROUP BY 1").fetchall())
    if not counts:
        return [], []
    first, last = min(counts), max(counts)
    periods = []
    year, month = int(first[:4]), int(first[5:7])
    while f"{year:04d}-{month:02d}" <= last:
        periods.append(f"{year:04d}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return periods, [int(counts.get(p, 0)) for p in periods]


def trend(conn: sqlite3.Connection, term: str, periods: list[str], titles: dict[int, sqlite3.Row],
          tz: ZoneInfo) -> TermTrend:
    rx = matcher(term)
    position = {p: i for i, p in enumerate(periods)}
    months = [0] * len(periods)
    by_conv: Counter[int] = Counter()
    mine_by_conv: Counter[int] = Counter()
    first: FirstUse | None = None
    for ts, conv_id, is_from_me, text in conn.execute(
        "SELECT ts, conv_id, is_from_me, text FROM messages WHERE kind IN ('text', 'attachment') "
        "AND text LIKE ? ESCAPE '\\' ORDER BY ts", (like_pattern(term),)
    ):
        if not rx.search(text.replace("’", "'")):
            continue
        period = datetime.fromtimestamp(ts, tz).strftime("%Y-%m")
        if period in position:
            months[position[period]] += 1
        by_conv[conv_id] += 1
        mine_by_conv[conv_id] += is_from_me
        if first is None and conv_id in titles:
            row = titles[conv_id]
            first = FirstUse(ts=ts, conv_id=conv_id, title=row["title"], kind=row["kind"], by_me=bool(is_from_me))
    people = [TermPerson(conv_id=c, title=titles[c]["title"], kind=titles[c]["kind"], uses=n, mine=mine_by_conv[c])
              for c, n in sorted(by_conv.items(), key=lambda kv: (-kv[1], kv[0])) if c in titles][:TOP_PEOPLE]
    return TermTrend(term=term, total=sum(by_conv.values()), mine=sum(mine_by_conv.values()), months=months,
                     people=people, first=first)


@router.get("/word-trend", response_model=WordTrend)
def word_trend(
    conn: Db,
    q: Annotated[str, Query(description="A word or phrase, or up to 4 separated by commas")],
) -> WordTrend:
    """How often a word or phrase came up each month, who uses it with you, and who said it first.

    **Reads message text** to count matches, but returns only counts, names and times.
    """
    require_built(conn)
    terms = split_terms(q)
    periods, messages = all_periods(conn)
    titles = {row["conv_id"]: row for row in conn.execute("SELECT conv_id, title, kind FROM dash_conversations")}
    tz = display_timezone(conn)
    return WordTrend(periods=periods, messages=messages,
                     terms=[trend(conn, term, periods, titles, tz) for term in terms])


@router.get("/word-trend/suggestions", response_model=list[Suggestion])
def suggestions(conn: Db, per_year: Annotated[int, Query(ge=1, le=5)] = 2) -> list[Suggestion]:
    """Words worth trying: your most distinctive words of each year (from the Words tab).

    **Returns words from messages.**
    """
    require_built(conn)
    picked = []
    for (year,) in conn.execute("SELECT DISTINCT key FROM dash_words WHERE scope = 'year' ORDER BY key"):
        picked += [Suggestion(token=token, year=year) for (token,) in conn.execute(
            "SELECT token FROM dash_words WHERE scope = 'year' AND key = ? AND kind = 'word' "
            "ORDER BY z DESC, token LIMIT ?", (year, per_year))]
    return picked
