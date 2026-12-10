"""The API behind the Explore screens: things to wander through rather than look up.

Each endpoint reads the precomputed dash_* tables (see explore_build.py for the
ones only Explore uses). Like the rest of the API, nothing here calls a model,
and only the endpoints whose docstring says so return message text.
"""

from __future__ import annotations

import json
import random
import sqlite3
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

import numpy as np
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from imrag.dashboard.deps import Db
from imrag.index.store import ChunkRow, IndexStore

router = APIRouter(prefix="/api/explore", tags=["explore"])

Kind = Literal["direct", "group"]


def require_built(conn: sqlite3.Connection) -> None:
    if conn.execute("SELECT COUNT(*) FROM dash_meta").fetchone()[0] == 0:
        raise HTTPException(503, "Dashboard tables are empty. Run `imrag dashboard build` first.")


def index_store(request: Request) -> IndexStore:
    """The search index, shared with /api/search (see create_app); a 503 if it is not built.

    Endpoints that use it are `async def`, like /api/search, so they all run on one
    thread and can share its SQLite connection.
    """
    store: IndexStore = request.app.state.index()
    return store


def optional_index(request: Request) -> IndexStore | None:
    """The search index, or None if it is not built (for screens that work without it)."""
    try:
        return index_store(request)
    except HTTPException:
        return None


def display_timezone(conn: sqlite3.Connection) -> ZoneInfo:
    row = conn.execute("SELECT value FROM dash_meta WHERE key = 'timezone'").fetchone()
    return ZoneInfo(json.loads(row[0]) if row else "UTC")


def month_index(period: str) -> int:
    """'2024-03' -> a month counter, so months can be subtracted."""
    year, month = period.split("-")
    return int(year) * 12 + int(month) - 1


def pick_peaks(months: list[tuple[str, int]], n: int, min_gap: int = 3) -> list[tuple[str, int]]:
    """The `n` busiest months, at least `min_gap` months apart, busiest first.

    Without the gap rule, one long busy stretch would fill every slot; with it,
    each peak is a separate chapter of the relationship.
    """
    peaks: list[tuple[str, int]] = []
    for period, messages in sorted(months, key=lambda m: (-m[1], m[0])):
        if len(peaks) == n:
            break
        if all(abs(month_index(period) - month_index(p)) >= min_gap for p, _ in peaks):
            peaks.append((period, messages))
    return peaks


# ---------------------------------------------------------------------------
# 1. Relationship timelines
# ---------------------------------------------------------------------------
class MonthCount(BaseModel):
    period: str = Field(description="'YYYY-MM'")
    messages: int


class PeakMonth(BaseModel):
    period: str
    messages: int
    summary: str | None = Field(description="That month's generated summary; null if not summarized (yet)")
    highlights: list[str]
    topics: list[str]
    tone: str | None


class Timeline(BaseModel):
    conv_id: int
    title: str
    kind: Kind
    messages: int
    months: list[MonthCount] = Field(description="Months with at least one message, in order")
    peaks: list[PeakMonth] = Field(description="The busiest months, at least 3 months apart, busiest first")


@router.get("/timelines", response_model=list[Timeline])
def timelines(
    conn: Db,
    kind: Kind | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 12,
    conv_id: Annotated[list[int] | None, Query(description="Only these conversations (repeatable)")] = None,
    peaks: Annotated[int, Query(ge=0, le=12)] = 3,
) -> list[Timeline]:
    """Messages per month for each of the busiest conversations, with each one's peak months.

    A peak month carries its summary when the summarizer has covered it; otherwise
    `summary` is null (summaries may still be filling in).
    """
    require_built(conn)
    where: list[str] = ["1 = 1"]
    params: list[Any] = []
    if kind:
        where.append("kind = ?")
        params.append(kind)
    if conv_id:
        where.append(f"conv_id IN ({', '.join('?' * len(conv_id))})")
        params.extend(conv_id)
    cards = conn.execute(
        f"SELECT conv_id, title, kind, messages FROM dash_conversations WHERE {' AND '.join(where)} "
        "ORDER BY messages DESC LIMIT ?",
        [*params, limit],
    ).fetchall()

    result = []
    for card in cards:
        months = [(row[0], row[1]) for row in conn.execute(
            "SELECT substr(day, 1, 7), SUM(sent + received) FROM dash_daily WHERE conv_id = ? GROUP BY 1 ORDER BY 1",
            (card["conv_id"],),
        )]
        peak_rows = []
        for period, messages in pick_peaks(months, peaks):
            summary = conn.execute(
                "SELECT summary, highlights, topics, tone FROM dash_month_summaries WHERE conv_id = ? AND period = ?",
                (card["conv_id"], period),
            ).fetchone()
            peak_rows.append(PeakMonth(
                period=period, messages=messages,
                summary=summary["summary"] if summary else None,
                highlights=json.loads(summary["highlights"]) if summary else [],
                topics=json.loads(summary["topics"]) if summary else [],
                tone=summary["tone"] if summary else None,
            ))
        result.append(Timeline(
            **dict(card), months=[MonthCount(period=p, messages=n) for p, n in months], peaks=peak_rows,
        ))
    return result


# ---------------------------------------------------------------------------
# 2. Who reaches out first, and double-texting
# ---------------------------------------------------------------------------
class StartCounts(BaseModel):
    my_starts: int = Field(description="Conversations you started (first message after 6+ hours of silence)")
    their_starts: int
    my_double_texts: int = Field(description="Messages you sent 30+ minutes after your own, with no reply between")
    their_double_texts: int


class YearStarts(StartCounts):
    year: str


class PersonStarts(StartCounts):
    conv_id: int
    title: str
    messages: int
    years: list[YearStarts]


class WhoStarts(BaseModel):
    overall: list[YearStarts] = Field(description="Every one-on-one conversation pooled, per year")
    people: list[PersonStarts] = Field(description="Most conversations first")


_START_SUMS = (
    "SUM(my_starts) AS my_starts, SUM(their_starts) AS their_starts, "
    "SUM(my_double_texts) AS my_double_texts, SUM(their_double_texts) AS their_double_texts"
)


@router.get("/who-starts", response_model=WhoStarts)
def who_starts(
    conn: Db,
    min_starts: Annotated[int, Query(ge=0, description="Leave out people with fewer conversations")] = 10,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> WhoStarts:
    """Who texts first after a silence, and who sends a second message without a reply, per person and year.

    One-on-one conversations only. Definitions are in the field descriptions.
    """
    require_built(conn)
    overall = [YearStarts(**dict(row)) for row in conn.execute(
        f"SELECT year, {_START_SUMS} FROM dash_who_starts GROUP BY year ORDER BY year"
    )]
    years: dict[int, list[YearStarts]] = {}
    for row in conn.execute("SELECT * FROM dash_who_starts ORDER BY conv_id, year"):
        data = dict(row)
        years.setdefault(data.pop("conv_id"), []).append(YearStarts(**data))
    people = [
        PersonStarts(**dict(row), years=years[row["conv_id"]])
        for row in conn.execute(
            f"SELECT s.conv_id, c.title, c.messages, {_START_SUMS} FROM dash_who_starts s "
            "JOIN dash_conversations c USING (conv_id) GROUP BY s.conv_id "
            "HAVING SUM(my_starts + their_starts) >= ? ORDER BY SUM(my_starts + their_starts) DESC LIMIT ?",
            (min_starts, limit),
        )
    ]
    return WhoStarts(overall=overall, people=people)


# ---------------------------------------------------------------------------
# 3. Reply speed by year
# ---------------------------------------------------------------------------
class YearReplies(BaseModel):
    year: str
    my_median_s: int | None = Field(description="Your median reply time that year, in seconds")
    my_p90_s: int | None = Field(description="Your slow replies: 90% of your replies were faster than this")
    my_replies: int
    their_median_s: int | None
    their_p90_s: int | None
    their_replies: int


class PersonReplies(BaseModel):
    conv_id: int
    title: str
    messages: int
    years: list[YearReplies]


class ReplySpeed(BaseModel):
    overall: list[YearReplies] = Field(description="Every one-on-one conversation pooled, per year")
    people: list[PersonReplies] = Field(description="Busiest first")


@router.get("/reply-speed", response_model=ReplySpeed)
def reply_speed(
    conn: Db,
    min_replies: Annotated[int, Query(ge=0, description="All-time replies needed in each direction")] = 20,
    limit: Annotated[int, Query(ge=1, le=500)] = 40,
) -> ReplySpeed:
    """How fast you and they reply, year by year, overall and per person (one-on-one only).

    A reply is the first message after the other person's message, within 24 hours,
    counted in the year it was sent.
    """
    require_built(conn)
    columns = "year, my_median_s, my_p90_s, my_replies, their_median_s, their_p90_s, their_replies"
    overall = [YearReplies(**dict(row)) for row in conn.execute(
        f"SELECT {columns} FROM dash_reply_years WHERE conv_id = 0 ORDER BY year"
    )]
    people = []
    for card in conn.execute(
        "SELECT c.conv_id, c.title, c.messages FROM dash_conversations c JOIN dash_response_times r USING (conv_id) "
        "WHERE r.period = 'all' AND r.my_replies >= ? AND r.their_replies >= ? ORDER BY c.messages DESC LIMIT ?",
        (min_replies, min_replies, limit),
    ).fetchall():
        years = [YearReplies(**dict(row)) for row in conn.execute(
            f"SELECT {columns} FROM dash_reply_years WHERE conv_id = ? ORDER BY year", (card["conv_id"],)
        )]
        people.append(PersonReplies(**dict(card), years=years))
    return ReplySpeed(overall=overall, people=people)


# ---------------------------------------------------------------------------
# 4. Closest people by year
# ---------------------------------------------------------------------------
class RankedPerson(BaseModel):
    conv_id: int
    title: str
    messages: int = Field(description="Messages that year")
    rank: int | None = Field(description="Rank that year among everyone of this kind; null if no messages")
    last_rank: int | None = Field(description="Rank the year before; null if no messages then (or first year)")


class ClosestYear(BaseModel):
    year: str
    messages: int = Field(description="All messages that year, in conversations of this kind")
    top: list[RankedPerson] = Field(description="The top few, by messages that year")
    rose: list[int] = Field(description="conv_ids in `top` that are new to it or moved up since last year")
    faded: list[RankedPerson] = Field(description="In last year's top but not this year's")


def rank_years(counts: list[tuple[str, int, int]]) -> dict[str, dict[int, tuple[int, int]]]:
    """(year, conv_id, messages) rows -> year -> {conv_id: (rank, messages)}, rank 1 = most messages.

    Ties go to the lower conv_id, so the ranking is stable from one build to the next.
    """
    by_year: dict[str, list[tuple[int, int]]] = {}
    for year, conv_id, messages in counts:
        by_year.setdefault(year, []).append((conv_id, messages))
    return {
        year: {conv_id: (rank, messages) for rank, (conv_id, messages)
               in enumerate(sorted(rows, key=lambda r: (-r[1], r[0])), start=1)}
        for year, rows in sorted(by_year.items())
    }


@router.get("/closest", response_model=list[ClosestYear])
def closest(
    conn: Db,
    top: Annotated[int, Query(ge=1, le=20)] = 5,
    kind: Literal["direct", "group", "all"] = "direct",
) -> list[ClosestYear]:
    """Your closest people each year (most messages), who rose into the top and who faded out of it.

    One-on-one conversations by default; `kind=all` ranks group chats alongside people.
    """
    require_built(conn)
    where, params = ("WHERE c.kind = ?", [kind]) if kind != "all" else ("", [])
    counts = conn.execute(
        "SELECT substr(d.day, 1, 4), d.conv_id, SUM(d.sent + d.received) FROM dash_daily d "
        f"JOIN dash_conversations c USING (conv_id) {where} GROUP BY 1, 2",
        params,
    ).fetchall()
    titles = dict(conn.execute("SELECT conv_id, title FROM dash_conversations").fetchall())
    ranks = rank_years([(year, conv_id, messages) for year, conv_id, messages in counts])

    result = []
    previous: dict[int, tuple[int, int]] = {}  # last year's ranking
    for year, ranking in ranks.items():
        leaders = [_ranked(c, titles[c], ranking, previous) for c in sorted(ranking, key=lambda c: ranking[c][0])[:top]]
        last_top = sorted((c for c, (rank, _) in previous.items() if rank <= top), key=lambda c: previous[c][0])
        result.append(ClosestYear(
            year=year,
            messages=sum(messages for _, messages in ranking.values()),
            top=leaders,
            rose=[p.conv_id for p in leaders if previous and (p.last_rank is None or p.last_rank > (p.rank or 0))],
            faded=[_ranked(c, titles[c], ranking, previous) for c in last_top if c not in {p.conv_id for p in leaders}],
        ))
        previous = ranking
    return result


def _ranked(conv_id: int, title: str, ranking: dict[int, tuple[int, int]],
            previous: dict[int, tuple[int, int]]) -> RankedPerson:
    """One person's place this year (`ranking`) and last year (`previous`)."""
    rank, messages = ranking.get(conv_id, (None, 0))
    last_rank = previous[conv_id][0] if conv_id in previous else None
    return RankedPerson(conv_id=conv_id, title=title, messages=messages, rank=rank, last_rank=last_rank)


# ---------------------------------------------------------------------------
# 5. Reactions
# ---------------------------------------------------------------------------
class Reactor(BaseModel):
    person_id: int
    name: str
    conv_id: int | None = Field(description="Their one-on-one conversation, if any")
    reactions: int = Field(description="Tapbacks they put on your messages (still showing)")
    my_messages: int = Field(description="Your messages in conversations they are in")
    labels: dict[str, int] = Field(description="Count per tapback kind (love, laugh, ...) or emoji")


class ReactedMessage(BaseModel):
    msg_id: int
    conv_id: int
    conversation: str
    ts: int
    kind: str = Field(description="'text' or 'attachment'")
    text: str | None = Field(description="The message text (null for a photo or file with no text)")
    attachment_kinds: str | None
    reactions: int
    labels: dict[str, int]


class Reactions(BaseModel):
    reactions_received: int
    reactions_given: int
    my_messages: int
    my_messages_reacted: int
    labels: dict[str, int] = Field(description="Tapbacks on your messages per kind, most first")
    people: list[Reactor] = Field(description="Most reactions first")
    top_messages: list[ReactedMessage] = Field(description="Your most-reacted messages")


@router.get("/reactions", response_model=Reactions)
def reactions(
    conn: Db,
    people: Annotated[int, Query(ge=1, le=500)] = 30,
    messages: Annotated[int, Query(ge=0, le=200)] = 30,
) -> Reactions:
    """Who reacts most to your messages, and your most-reacted messages.

    **Returns message text** (in `top_messages`), like /api/search does.
    """
    require_built(conn)
    reactors = [
        Reactor(**{**dict(row), "labels": json.loads(row["labels"])})
        for row in conn.execute("SELECT * FROM dash_reactors ORDER BY reactions DESC, name LIMIT ?", (people,))
    ]
    labels: dict[str, int] = {}
    for (raw,) in conn.execute("SELECT labels FROM dash_reactors"):
        for label, count in json.loads(raw).items():
            labels[label] = labels.get(label, 0) + count
    top = [
        ReactedMessage(**{**dict(row), "labels": json.loads(row["labels"])})
        for row in conn.execute(
            "SELECT t.msg_id, t.conv_id, c.title AS conversation, t.ts, m.kind, m.text, m.attachment_kinds, "
            "t.reactions, t.labels FROM dash_top_reacted t JOIN messages m USING (msg_id) "
            "JOIN dash_conversations c ON c.conv_id = t.conv_id ORDER BY t.reactions DESC, t.ts DESC LIMIT ?",
            (messages,),
        )
    ]
    my_messages, given = conn.execute("SELECT SUM(sent), SUM(reactions_given) FROM dash_conversations").fetchone()
    row = conn.execute("SELECT value FROM dash_meta WHERE key = 'explore'").fetchone()
    built = json.loads(row[0]) if row else {}
    received = built.get("reactions", {})  # counted by build_reactions; empty until the next build
    return Reactions(
        reactions_received=received.get("reactions_received", 0), reactions_given=given or 0,
        my_messages=my_messages or 0, my_messages_reacted=received.get("messages_reacted", 0),
        labels=dict(sorted(labels.items(), key=lambda item: -item[1])),
        people=reactors, top_messages=top,
    )


# ---------------------------------------------------------------------------
# 6. Words and emoji
# ---------------------------------------------------------------------------
class Token(BaseModel):
    token: str
    n: int = Field(description="Times used in this scope")
    z: float = Field(description="How distinctive (log-odds z-score); 1.96 or more is significant")


class WordScope(BaseModel):
    key: str = Field(description="'all', a year, or a conv_id")
    title: str = Field(description="'You', the year, or the person's name")
    conv_id: int | None
    messages: int = Field(description="Text messages in this scope")
    words: int
    emoji: int
    distinctive_words: list[Token] = Field(description="Most distinctive first")
    distinctive_emoji: list[Token]
    top_emoji: list[Token] = Field(description="Most used first")


class Words(BaseModel):
    me: WordScope | None = Field(description="Your words against everything you wrote and received one-on-one")
    years: list[WordScope] = Field(description="Your words each year against your other years, oldest first")
    people: list[WordScope] = Field(description="Their words to you against everyone's, most messages first")


def _word_scope(conn: sqlite3.Connection, row: sqlite3.Row, title: str, conv_id: int | None, top: int) -> WordScope:
    tokens: dict[str, list[Token]] = {"word": [], "emoji": []}
    for kind, token, n, z in conn.execute(
        "SELECT kind, token, n, z FROM dash_words WHERE scope = ? AND key = ?", (row["scope"], row["key"])
    ):
        tokens[kind].append(Token(token=token, n=n, z=z))

    def best(items: list[Token], by: str) -> list[Token]:
        if by == "z":
            items = [t for t in items if t.z >= 1.96]
        return sorted(items, key=lambda t: (-getattr(t, by), t.token))[:top]

    return WordScope(
        key=row["key"], title=title, conv_id=conv_id, messages=row["messages"], words=row["words"],
        emoji=row["emoji"], distinctive_words=best(tokens["word"], "z"),
        distinctive_emoji=best(tokens["emoji"], "z"), top_emoji=best(tokens["emoji"], "n"),
    )


@router.get("/words", response_model=Words)
def words(
    conn: Db,
    top: Annotated[int, Query(ge=1, le=30)] = 15,
    people: Annotated[int, Query(ge=0, le=500)] = 40,
) -> Words:
    """Your words and emoji by year, and each person's signature words and emoji.

    Text messages only. **Returns message-derived content** (words people wrote), like
    /api/search returns text. Scopes with fewer than 500 words are left out.
    """
    require_built(conn)
    scopes = conn.execute("SELECT * FROM dash_word_scopes").fetchall()
    titles = dict(conn.execute("SELECT conv_id, title FROM dash_conversations").fetchall())
    me = next((_word_scope(conn, row, "You", None, top) for row in scopes if row["scope"] == "me"), None)
    years = [_word_scope(conn, row, row["key"], None, top)
             for row in sorted(scopes, key=lambda r: r["key"]) if row["scope"] == "year"]
    person_rows = sorted((row for row in scopes if row["scope"] == "person"), key=lambda r: -r["messages"])[:people]
    return Words(me=me, years=years, people=[
        _word_scope(conn, row, titles.get(int(row["key"]), "?"), int(row["key"]), top) for row in person_rows
    ])


# ---------------------------------------------------------------------------
# Shared by 7 to 11: one day, and windows (stretches of conversation from the index)
# ---------------------------------------------------------------------------
_DAY = r"^\d{4}-\d{2}-\d{2}$"


class Window(BaseModel):
    chunk_id: int
    conv_id: int
    conversation: str
    start_ts: int
    end_ts: int
    messages: int
    text: str = Field(description="The window as indexed: one 'Sender: text' line per message")


class DayPerson(BaseModel):
    conv_id: int
    title: str
    kind: Kind
    messages: int


class MonthNote(BaseModel):
    conv_id: int
    title: str
    period: str
    summary: str
    tone: str


class ThreadNote(BaseModel):
    conv_id: int
    conversation: str
    title: str
    summary: str
    start_ts: int
    end_ts: int
    messages: int


class DayDetail(BaseModel):
    day: str = Field(description="'YYYY-MM-DD' in the display timezone")
    messages: int
    sent: int
    received: int
    people: list[DayPerson] = Field(description="Conversations active that day, busiest first")
    threads: list[ThreadNote] = Field(description="Summarized exchanges that touch that day")
    months: list[MonthNote] = Field(description="That month's summary for the day's busiest conversations")
    windows: list[Window] = Field(description="The day's biggest windows, with text (empty unless asked for)")


def windows_from(conn: sqlite3.Connection, chunks: list[ChunkRow]) -> list[Window]:
    titles = dict(conn.execute("SELECT conv_id, title FROM dash_conversations").fetchall())
    return [Window(chunk_id=c.chunk_id, conv_id=c.conv_id, conversation=titles.get(c.conv_id, "?"),
                   start_ts=c.start_ts, end_ts=c.end_ts, messages=c.n_messages, text=c.text) for c in chunks]


def day_bounds(day: str, tz: ZoneInfo) -> tuple[int, int]:
    """[start, end) of a local day as Unix seconds."""
    start = datetime.fromisoformat(day).replace(tzinfo=tz)
    return int(start.timestamp()), int((start + timedelta(days=1)).timestamp())


def day_detail(conn: sqlite3.Connection, store: IndexStore | None, day: str, tz: ZoneInfo,
               windows: int = 0, people: int = 8) -> DayDetail:
    """Everything known about one day: who you talked to, its threads and month summaries, its windows."""
    rows = conn.execute(
        "SELECT d.conv_id, c.title, c.kind, d.sent, d.received FROM dash_daily d JOIN dash_conversations c "
        "USING (conv_id) WHERE d.day = ? ORDER BY d.sent + d.received DESC, d.conv_id",
        (day,),
    ).fetchall()
    start, end = day_bounds(day, tz)
    threads = [ThreadNote(**dict(row)) for row in conn.execute(
        "SELECT t.conv_id, c.title AS conversation, t.title, t.summary, t.start_ts, t.end_ts, t.messages "
        "FROM dash_threads t JOIN dash_conversations c USING (conv_id) WHERE t.start_ts < ? AND t.end_ts >= ? "
        "ORDER BY t.messages DESC LIMIT 6",
        (end, start),
    )]
    busiest = [row["conv_id"] for row in rows[:3]]
    months = [MonthNote(**dict(row)) for row in conn.execute(
        "SELECT m.conv_id, c.title, m.period, m.summary, m.tone FROM dash_month_summaries m "
        f"JOIN dash_conversations c USING (conv_id) WHERE m.period = ? AND m.conv_id IN ({','.join('?' * len(busiest))})",
        [day[:7], *busiest],
    )] if busiest else []
    months.sort(key=lambda m: busiest.index(m.conv_id))
    chunks = store.chunks_overlapping(start, end, windows) if store is not None and windows else []
    return DayDetail(
        day=day, messages=sum(r["sent"] + r["received"] for r in rows), sent=sum(r["sent"] for r in rows),
        received=sum(r["received"] for r in rows),
        people=[DayPerson(conv_id=r["conv_id"], title=r["title"], kind=r["kind"], messages=r["sent"] + r["received"])
                for r in rows[:people]],
        threads=threads, months=months, windows=windows_from(conn, chunks),
    )


@router.get("/day", response_model=DayDetail)
async def one_day(
    request: Request,
    conn: Db,
    day: Annotated[str, Query(pattern=_DAY, description="YYYY-MM-DD")],
    windows: Annotated[int, Query(ge=0, le=20)] = 4,
) -> DayDetail:
    """One day: who you talked to, its threads and month summaries, and its biggest windows.

    **Returns message text** (in `windows`) like /api/search. Without a search index,
    `windows` is empty and everything else still works.
    """
    require_built(conn)
    return day_detail(conn, optional_index(request), day, display_timezone(conn), windows)


# ---------------------------------------------------------------------------
# 7. On this day
# ---------------------------------------------------------------------------
class Moment(DayDetail):
    years_ago: int


class OnThisDay(BaseModel):
    day: str = Field(description="The day looked back from (today unless asked)")
    first_day: str | None = Field(description="Your first day with messages, to know how far back to go")
    moments: list[Moment] = Field(description="One per year asked for, nearest first, including quiet days")


def years_before(day: date, years: int) -> date:
    """The same date `years` earlier; 29 February becomes the 28th in a non-leap year."""
    try:
        return day.replace(year=day.year - years)
    except ValueError:
        return day.replace(year=day.year - years, day=28)


@router.get("/on-this-day", response_model=OnThisDay)
async def on_this_day(
    request: Request,
    conn: Db,
    day: Annotated[str | None, Query(pattern=_DAY, description="Look back from this day (default today)")] = None,
    years_ago: Annotated[list[int] | None, Query(description="Repeatable, 1 to 30 (default 1, 2 and 5)")] = None,
    windows: Annotated[int, Query(ge=0, le=10)] = 3,
) -> OnThisDay:
    """What was happening on this date 1, 2 and 5 years ago (or the years asked for).

    **Returns message text** (in each moment's `windows`).
    """
    require_built(conn)
    tz = display_timezone(conn)
    anchor = date.fromisoformat(day) if day else datetime.now(tz).date()
    store = optional_index(request)
    first_day = conn.execute("SELECT MIN(day) FROM dash_daily").fetchone()[0]
    moments = []
    for n in sorted({y for y in (years_ago or [1, 2, 5]) if 1 <= y <= 30}):
        detail = day_detail(conn, store, years_before(anchor, n).isoformat(), tz, windows)
        moments.append(Moment(**detail.model_dump(), years_ago=n))
    return OnThisDay(day=anchor.isoformat(), first_day=first_day, moments=moments)


# ---------------------------------------------------------------------------
# 8. Biggest days ever
# ---------------------------------------------------------------------------
class BigDay(DayDetail):
    rank: int
    ranked_messages: int = Field(description="The messages the ranking counted: all, or only with `conv_id`")


@router.get("/biggest-days", response_model=list[BigDay])
def biggest_days(
    conn: Db,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    conv_id: Annotated[int | None, Query(description="Only count messages with this conversation")] = None,
) -> list[BigDay]:
    """Your days with the most messages (or the most with one conversation), each with its detail.

    No windows here (use /day for a day's text); threads and month summaries are included.
    """
    require_built(conn)
    tz = display_timezone(conn)
    where, params = ("WHERE conv_id = ?", [conv_id]) if conv_id is not None else ("", [])
    days = conn.execute(
        f"SELECT day, SUM(sent + received) AS n FROM dash_daily {where} GROUP BY day ORDER BY n DESC, day LIMIT ?",
        [*params, limit],
    ).fetchall()
    return [
        BigDay(**day_detail(conn, None, day, tz).model_dump(), rank=rank, ranked_messages=n)
        for rank, (day, n) in enumerate(days, start=1)
    ]



# ---------------------------------------------------------------------------
# 9. Surprise me (and one window by id, which 10 and 11 use too)
# ---------------------------------------------------------------------------
class WindowDetail(Window):
    month: MonthNote | None = Field(description="The summary of that conversation's month, if there is one")


def window_detail(conn: sqlite3.Connection, store: IndexStore, chunk_id: int) -> WindowDetail:
    chunks = store.get_chunks([chunk_id])
    if chunk_id not in chunks:
        raise HTTPException(404, f"No window {chunk_id} in the index.")
    window = windows_from(conn, [chunks[chunk_id]])[0]
    period = datetime.fromtimestamp(window.start_ts, display_timezone(conn)).strftime("%Y-%m")
    row = conn.execute(
        "SELECT m.conv_id, c.title, m.period, m.summary, m.tone FROM dash_month_summaries m "
        "JOIN dash_conversations c USING (conv_id) WHERE m.conv_id = ? AND m.period = ?",
        (window.conv_id, period),
    ).fetchone()
    return WindowDetail(**window.model_dump(), month=MonthNote(**dict(row)) if row else None)


@router.get("/window", response_model=WindowDetail)
async def one_window(request: Request, conn: Db, chunk_id: int) -> WindowDetail:
    """One window by id, with its month's summary. **Returns message text.**"""
    require_built(conn)
    return window_detail(conn, index_store(request), chunk_id)


class Surprise(WindowDetail):
    min_messages: int = Field(description="The size threshold used")
    pool: int = Field(description="How many windows were that big: the odds were 1 in this")


@router.get("/surprise", response_model=Surprise)
async def surprise(
    request: Request,
    conn: Db,
    min_messages: Annotated[int | None, Query(ge=1, description="Default: the biggest quarter of windows")] = None,
    seed: Annotated[int | None, Query(description="Same seed, same window (for tests and sharing)")] = None,
) -> Surprise:
    """A random substantial window from anywhere in your history. **Returns message text.**"""
    require_built(conn)
    store = index_store(request)
    threshold = min_messages or max(2, store.size_quantile(0.75))
    pool = store.chunk_ids_with(threshold)
    if not pool:
        raise HTTPException(404, f"No window has {threshold} or more messages.")
    chunk_id = random.Random(seed).choice(pool)
    return Surprise(**window_detail(conn, store, chunk_id).model_dump(), min_messages=threshold, pool=len(pool))



# ---------------------------------------------------------------------------
# 10. Similar moments
# ---------------------------------------------------------------------------
class Match(Window):
    score: float = Field(description="Cosine similarity of the two windows' embeddings (1 = same meaning)")


class Similar(BaseModel):
    source: WindowDetail
    matches: list[Match] = Field(description="Closest first; at most one per conversation and month")


SameConversation = Literal["any", "same", "other"]


def nearest_elsewhere(
    embedded: tuple[np.ndarray[Any, Any], ...], chunk_id: int, k: int, min_gap_s: int,
    month_of: Any, conversation: SameConversation = "any",
) -> list[tuple[int, float]]:
    """The `k` windows closest in meaning to `chunk_id` that are at least `min_gap_s` away in time.

    `embedded` is IndexStore.embedded(): (chunk_ids, conv_ids, start_ts, end_ts, unit vectors).
    One dot product per window gives every cosine similarity at once. Overlapping windows
    from the same stretch would crowd the list, so only the best one per conversation and
    month (`month_of(ts)`) is kept. Returns [(chunk_id, score)], best first.
    """
    chunk_ids, conv_ids, starts, _, matrix = embedded
    row = int(np.searchsorted(chunk_ids, chunk_id))
    if row >= len(chunk_ids) or chunk_ids[row] != chunk_id:
        raise KeyError(chunk_id)
    scores = matrix @ matrix[row]
    allowed = np.abs(starts - starts[row]) >= min_gap_s
    allowed[row] = False  # never the window itself, even with no gap
    if conversation == "same":
        allowed &= conv_ids == conv_ids[row]
    elif conversation == "other":
        allowed &= conv_ids != conv_ids[row]
    scores = np.where(allowed, scores, -np.inf)
    shortlist = min(len(scores), k * 20)  # plenty, after skipping repeats of a conversation-month
    if shortlist == 0:
        return []
    top = np.argpartition(-scores, shortlist - 1)[:shortlist]
    picked: list[tuple[int, float]] = []
    seen: set[tuple[int, str]] = set()
    for i in top[np.argsort(-scores[top], kind="stable")]:
        if not np.isfinite(scores[i]) or len(picked) == k:
            break
        key = (int(conv_ids[i]), month_of(int(starts[i])))
        if key not in seen:
            seen.add(key)
            picked.append((int(chunk_ids[i]), float(scores[i])))
    return picked


@router.get("/similar", response_model=Similar)
async def similar(
    request: Request,
    conn: Db,
    chunk_id: int,
    k: Annotated[int, Query(ge=1, le=30)] = 8,
    min_gap_days: Annotated[int, Query(ge=0, le=3650, description="How far away in time a match must be")] = 60,
    conversation: Annotated[SameConversation, Query(description="Matches from any, the same, or other conversations")] = "any",
) -> Similar:
    """Moments from other times that were about the same thing as this window.

    Uses the window vectors already in the search index (no model call). **Returns message text.**
    """
    require_built(conn)
    store = index_store(request)
    tz = display_timezone(conn)
    source = window_detail(conn, store, chunk_id)
    try:
        nearest = nearest_elsewhere(store.embedded(), chunk_id, k, min_gap_days * 86400,
                                    lambda ts: datetime.fromtimestamp(ts, tz).strftime("%Y-%m"), conversation)
    except KeyError:
        raise HTTPException(404, f"Window {chunk_id} has no vector yet (run `imrag index`).") from None
    chunks = store.get_chunks([c for c, _ in nearest])
    windows = {w.chunk_id: w for w in windows_from(conn, list(chunks.values()))}
    return Similar(source=source, matches=[
        Match(**windows[c].model_dump(), score=round(score, 4)) for c, score in nearest if c in windows
    ])


# ---------------------------------------------------------------------------
# 11. The map of all windows
# ---------------------------------------------------------------------------
class MapConversation(BaseModel):
    conv_id: int
    title: str
    kind: Kind
    points: int
    has_map: bool = Field(description="True if /map/person has a map of this conversation alone")


class MapPoints(BaseModel):
    """Every window as a point. Parallel lists (index i is one window) keep 40k points compact."""

    method: Literal["tsne", "pca"] = Field(description="How the points were laid out")
    explained: list[float] = Field(description="PCA only: share of the vectors' variance along x and along y")
    chunk_id: list[int]
    conv_id: list[int]
    ts: list[int] = Field(description="When each window starts")
    messages: list[int]
    x: list[float] = Field(description="0..1, left to right")
    y: list[float] = Field(description="0..1, bottom to top")
    conversations: list[MapConversation] = Field(description="Conversations on the map, most windows first")


@router.get("/map", response_model=MapPoints)
def window_map(conn: Db) -> MapPoints:
    """A 2D map of every window by meaning: nearby points were about similar things.

    Built by `imrag dashboard build` (t-SNE of the search index's vectors). Ids and
    coordinates only, no text; ask /window for a point's text.
    """
    require_built(conn)
    source = conn.execute("SELECT explained, method FROM dash_map_source WHERE id = 1").fetchone()
    rows = conn.execute("SELECT chunk_id, conv_id, start_ts, n_messages, x, y FROM dash_map ORDER BY chunk_id").fetchall()

    def column(i: int) -> list[Any]:
        return [row[i] for row in rows]

    conversations = [MapConversation(**dict(row)) for row in conn.execute(
        "SELECT m.conv_id, c.title, c.kind, COUNT(*) AS points, "
        "EXISTS (SELECT 1 FROM dash_map_regions r WHERE r.conv_id = m.conv_id) AS has_map "
        "FROM dash_map m JOIN dash_conversations c USING (conv_id) GROUP BY m.conv_id ORDER BY points DESC, m.conv_id"
    )]
    return MapPoints(
        method=source["method"] if source else "tsne",
        explained=json.loads(source["explained"]) if source else [],
        chunk_id=column(0), conv_id=column(1), ts=column(2), messages=column(3), x=column(4), y=column(5),
        conversations=conversations,
    )


class MapRegion(BaseModel):
    region: int
    x: float = Field(description="Where to put the label, 0..1")
    y: float
    windows: int
    from_ts: int = Field(description="The middle 80% of the region's windows start between from_ts and to_ts")
    to_ts: int
    words: list[str] = Field(description="Up to 4 words typed far more here than elsewhere in this conversation")


class PersonMap(BaseModel):
    """One conversation's windows, laid out from its own windows only. Parallel lists, as in MapPoints."""

    conv_id: int
    title: str
    kind: Kind
    chunk_id: list[int]
    ts: list[int]
    messages: list[int]
    x: list[float] = Field(description="0..1, left to right (same scale as y)")
    y: list[float] = Field(description="0..1, bottom to top")
    region: list[int] = Field(description="Which of `regions` each window is in")
    regions: list[MapRegion] = Field(description="Groups of nearby windows, biggest first")


@router.get("/map/person", response_model=PersonMap)
def person_map(conn: Db, conv_id: int) -> PersonMap:
    """The map of one conversation (only those with enough windows have one: see `has_map` in /map).

    **Returns words from messages** (each region's distinctive words); no message text.
    """
    require_built(conn)
    conv = conn.execute("SELECT title, kind FROM dash_conversations WHERE conv_id = ?", (conv_id,)).fetchone()
    rows = conn.execute(
        "SELECT p.chunk_id, m.start_ts, m.n_messages, p.x, p.y, p.region FROM dash_map_person p "
        "JOIN dash_map m USING (chunk_id) WHERE p.conv_id = ? ORDER BY p.chunk_id", (conv_id,)
    ).fetchall()
    if conv is None or not rows:
        raise HTTPException(404, "no map for that conversation")
    regions = [MapRegion(region=r["region"], x=r["x"], y=r["y"], windows=r["windows"], from_ts=r["from_ts"],
                         to_ts=r["to_ts"], words=json.loads(r["words"])) for r in conn.execute(
        "SELECT * FROM dash_map_regions WHERE conv_id = ? ORDER BY region", (conv_id,))]
    return PersonMap(
        conv_id=conv_id, title=conv["title"], kind=conv["kind"],
        chunk_id=[r[0] for r in rows], ts=[r[1] for r in rows], messages=[r[2] for r in rows],
        x=[r[3] for r in rows], y=[r[4] for r in rows], region=[r[5] for r in rows], regions=regions,
    )
