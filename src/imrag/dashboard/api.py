"""The local HTTP API for the dashboard: read-only views over the dash_* tables,
plus search and ask.

It binds to 127.0.0.1 only and makes no outbound calls of its own (answering a
question goes through the same local-only model client as everything else).
Interactive docs are served at /docs, and the OpenAPI schema at /openapi.json.

The dashboard page itself (plain HTML, CSS and JavaScript in `static/`, no build
step) is served from `/`, with a Content-Security-Policy that lets it talk to
this server and nothing else.

Run with `imrag serve`. Build the tables first with `imrag dashboard build`.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.responses import Response
from starlette.types import Scope

from imrag import __version__
from imrag.config import Config
from imrag.dashboard import explore, media, rhythms, style, word_trends, year_review
from imrag.dashboard.deps import Db, _db  # noqa: F401  (_db is used by the tests)
from imrag.db import open_app_db
from imrag.index import IndexMismatch
from imrag.llm import HostUnavailable, LLMError
from imrag.retrieval import RagEngine
from imrag.retrieval.followup import Turn


# ---------------------------------------------------------------------------
# Response shapes (these are the contract; see HANDOFF.md for examples)
# ---------------------------------------------------------------------------
class Totals(BaseModel):
    messages: int
    sent: int
    received: int
    conversations: int
    active_days: int
    longest_streak: int = Field(description="Longest run of consecutive days with any message")
    first_ts: int | None = Field(description="Unix seconds of the earliest message")
    last_ts: int | None


class SummaryCoverage(BaseModel):
    month_summaries: int = Field(description="Conversation-months that have a summary")
    months_eligible: int = Field(description="Conversation-months large enough to be summarized")
    profiles: int
    threads: int
    model: str | None
    prompt_version: str | None


class TopicCount(BaseModel):
    topic: str
    messages: float


class Profile(BaseModel):
    summary: str
    recent: str
    topics: list[str]


class Conversation(BaseModel):
    conv_id: int
    title: str
    kind: Literal["direct", "group"]
    members: list[str]
    messages: int
    sent: int
    received: int
    attachments: int
    reactions_given: int
    reactions_received: int
    first_ts: int
    last_ts: int
    active_days: int
    longest_streak: int
    top_topics: list[TopicCount]
    profile: Profile | None = Field(description="Null until the summarizer has covered this conversation")


class BusiestHour(BaseModel):
    dow: int = Field(description="0 = Monday ... 6 = Sunday")
    hour: int
    messages: int


class Overview(BaseModel):
    built_at: int
    timezone: str
    my_name: str
    totals: Totals
    summaries: SummaryCoverage
    busiest_hour: BusiestHour | None
    top_conversations: list[Conversation]


class ActivityPoint(BaseModel):
    period: str = Field(description="'YYYY-MM-DD' (day; for week, the Monday), or 'YYYY-MM' (month)")
    sent: int
    received: int


class HourCell(BaseModel):
    dow: int = Field(description="0 = Monday ... 6 = Sunday")
    hour: int
    sent: int
    received: int


class ResponseTime(BaseModel):
    conv_id: int
    title: str
    period: str = Field(description="'all' or 'YYYY-MM'")
    my_median_s: int | None
    my_p90_s: int | None
    my_replies: int
    their_median_s: int | None
    their_p90_s: int | None
    their_replies: int


class MonthSummary(BaseModel):
    conv_id: int
    title: str
    period: str
    messages: int
    summary: str
    highlights: list[str]
    topics: list[str]
    tone: str


class TopicPoint(BaseModel):
    period: str = Field(description="'YYYY-MM', 'YYYY-Qn' or 'YYYY'")
    topic: str
    messages: float


class Thread(BaseModel):
    thread_id: int
    conv_id: int
    conversation: str
    title: str
    summary: str
    start_ts: int
    end_ts: int
    messages: int


class ConversationDetail(BaseModel):
    conversation: Conversation
    activity: list[ActivityPoint] = Field(description="Monthly")
    response_times: list[ResponseTime] = Field(description="'all' first, then monthly")
    months: list[MonthSummary]
    threads: list[Thread]


class Citation(BaseModel):
    msg_id: int
    ts: int
    when: str
    sender: str
    conversation: str
    text: str


class AskTurn(BaseModel):
    question: str = Field(max_length=2000)
    answer: str = Field(max_length=4000)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    history: list[AskTurn] = Field(
        default_factory=list, max_length=10,
        description="Earlier questions and answers in this conversation, oldest first. When given, the "
                    "question is a follow-up and is rewritten to stand on its own before searching.")


class AskResponse(BaseModel):
    status: Literal["answered", "answered_uncited", "not_found"]
    answer: str
    citations: list[Citation]
    asked: str = Field(description="The question that was searched and answered: the follow-up rewritten "
                                   "to stand on its own, or the question as sent")


class SearchHit(BaseModel):
    chunk_id: int
    conv_id: int
    conversation: str
    start_ts: int
    end_ts: int
    messages: int
    score: float
    text: str


class Health(BaseModel):
    status: str
    version: str
    dashboard_built: bool


Granularity = Literal["day", "week", "month"]
_PERIOD_SQL = {
    "day": "day",
    "week": "date(day, 'weekday 0', '-6 days')",  # the Monday of that week
    "month": "substr(day, 1, 7)",
}
_TOPIC_PERIOD_SQL = {
    "month": "period",
    "quarter": "substr(period, 1, 4) || '-Q' || ((CAST(substr(period, 6, 2) AS INTEGER) + 2) / 3)",
    "year": "substr(period, 1, 4)",
}
_DAY = r"^\d{4}-\d{2}-\d{2}$"


def _conversation(row: sqlite3.Row) -> Conversation:
    data = dict(row)
    data["members"] = json.loads(data["members"])
    data["top_topics"] = json.loads(data["top_topics"])
    data["profile"] = json.loads(data["profile"]) if data["profile"] else None
    return Conversation(**data)


def _month_summary(row: sqlite3.Row) -> MonthSummary:
    data = dict(row)
    data["highlights"] = json.loads(data["highlights"])
    data["topics"] = json.loads(data["topics"])
    return MonthSummary(**data)


STATIC_DIR = Path(__file__).parent / "static"

# The browser enforces this on the dashboard page: scripts, styles, images and
# API calls may come only from this server. Nothing can be loaded from, or sent
# to, anywhere else, even by mistake.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self'; "
    "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)


class DashboardFiles(StaticFiles):
    """The dashboard's static files, sent with the policy above and never cached stale."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        response.headers["Cache-Control"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


def create_app(cfg: Config, engine_factory: Callable[[Config], RagEngine] | None = None) -> FastAPI:
    """Build the FastAPI app for `cfg` (one database, one index).

    `engine_factory` replaces how the search/answer engine is opened; tests and
    the docs-example script use it to supply scripted models.
    """
    app = FastAPI(
        title="imrag local API",
        version=__version__,
        description="Local, read-only dashboard data over your own iMessage history. "
                    "All timestamps are Unix seconds (UTC); days, hours and months use the timezone "
                    "reported by /api/overview.",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^http://(localhost|127\.0\.0\.1)(:\d+)?$",  # a UI dev server on this machine
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )
    engine_holder: dict[str, RagEngine] = {}

    app.state.cfg = cfg
    app.state.index = lambda: engine().store  # Explore reads windows and vectors from the same index
    open_app_db(cfg.paths.app_db).close()  # create the file and apply migrations once, up front

    def meta(conn: sqlite3.Connection) -> dict[str, Any]:
        rows = {key: json.loads(value) for key, value in conn.execute("SELECT key, value FROM dash_meta")}
        if not rows:
            raise HTTPException(503, "Dashboard tables are empty. Run `imrag dashboard build` first.")
        return rows

    def engine() -> RagEngine:
        # Created on first use and kept. The search/ask endpoints are `async def`, so they
        # all run on the event-loop thread and share this one engine safely.
        if "engine" not in engine_holder:
            try:
                engine_holder["engine"] = (engine_factory or RagEngine.open)(cfg)
            except (FileNotFoundError, IndexMismatch) as exc:
                raise HTTPException(503, f"Search index unavailable: {exc}") from exc
        return engine_holder["engine"]

    @app.get("/api/health", response_model=Health)
    def health(conn: Db) -> Health:
        built = conn.execute("SELECT COUNT(*) FROM dash_meta").fetchone()[0] > 0
        return Health(status="ok", version=__version__, dashboard_built=built)

    @app.get("/api/overview", response_model=Overview)
    def overview(conn: Db, top: Annotated[int, Query(ge=1, le=50)] = 8) -> Overview:
        """Headline numbers, summary coverage, the busiest hour and the most active conversations."""
        info = meta(conn)
        busiest = conn.execute(
            "SELECT dow, hour, SUM(sent + received) AS messages FROM dash_hourly GROUP BY dow, hour "
            "ORDER BY messages DESC LIMIT 1"
        ).fetchone()
        rows = conn.execute("SELECT * FROM dash_conversations ORDER BY messages DESC LIMIT ?", (top,))
        return Overview(
            built_at=info["built_at"], timezone=info["timezone"], my_name=info["my_name"],
            totals=Totals(**info["totals"]), summaries=SummaryCoverage(**info["summaries"]),
            busiest_hour=BusiestHour(**dict(busiest)) if busiest else None,
            top_conversations=[_conversation(row) for row in rows],
        )

    @app.get("/api/activity", response_model=list[ActivityPoint])
    def activity(
        conn: Db,
        granularity: Granularity = "month",
        conv_id: int | None = None,
        start: Annotated[str | None, Query(pattern=_DAY, description="First day, YYYY-MM-DD")] = None,
        end: Annotated[str | None, Query(pattern=_DAY, description="Last day, YYYY-MM-DD")] = None,
    ) -> list[ActivityPoint]:
        """Messages sent and received per day, week or month, optionally for one conversation."""
        where: list[str] = ["1 = 1"]
        params: list[Any] = []
        if conv_id is not None:
            where.append("conv_id = ?")
            params.append(conv_id)
        if start:
            where.append("day >= ?")
            params.append(start)
        if end:
            where.append("day <= ?")
            params.append(end)
        period = _PERIOD_SQL[granularity]
        rows = conn.execute(
            f"SELECT {period} AS period, SUM(sent) AS sent, SUM(received) AS received FROM dash_daily "
            f"WHERE {' AND '.join(where)} GROUP BY 1 ORDER BY 1",
            params,
        )
        return [ActivityPoint(**dict(row)) for row in rows]

    @app.get("/api/hours", response_model=list[HourCell])
    def hours(conn: Db, conv_id: int | None = None) -> list[HourCell]:
        """Weekday x hour grid of message counts (only cells with messages are returned)."""
        where, params = ("WHERE conv_id = ?", [conv_id]) if conv_id is not None else ("", [])
        rows = conn.execute(
            f"SELECT dow, hour, SUM(sent) AS sent, SUM(received) AS received FROM dash_hourly {where} "
            "GROUP BY dow, hour ORDER BY dow, hour",
            params,
        )
        return [HourCell(**dict(row)) for row in rows]

    @app.get("/api/response-times", response_model=list[ResponseTime])
    def response_times(
        conn: Db,
        conv_id: int | None = None,
        min_replies: Annotated[int, Query(ge=0)] = 20,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> list[ResponseTime]:
        """Median and 90th-percentile reply times in direct conversations.

        Without `conv_id`: one all-time row per conversation with at least `min_replies` replies
        in each direction, busiest first. With `conv_id`: that conversation's all-time row, then
        one row per month.
        """
        base = ("SELECT r.*, c.title FROM dash_response_times r JOIN dash_conversations c USING (conv_id) ")
        if conv_id is not None:
            rows = conn.execute(base + "WHERE r.conv_id = ? ORDER BY r.period = 'all' DESC, r.period", (conv_id,))
        else:
            rows = conn.execute(
                base + "WHERE r.period = 'all' AND r.my_replies >= ? AND r.their_replies >= ? "
                "ORDER BY c.messages DESC LIMIT ?",
                (min_replies, min_replies, limit),
            )
        return [ResponseTime(**dict(row)) for row in rows]

    @app.get("/api/conversations", response_model=list[Conversation])
    def conversations(
        conn: Db,
        kind: Literal["direct", "group"] | None = None,
        q: Annotated[str | None, Query(description="Filter by title (substring)")] = None,
        sort: Literal["messages", "recent"] = "messages",
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> list[Conversation]:
        """Conversation cards: counts, dates, streaks, top topics and (when summarized) a profile."""
        where: list[str] = ["1 = 1"]
        params: list[Any] = []
        if kind:
            where.append("kind = ?")
            params.append(kind)
        if q:
            where.append("title LIKE ?")
            params.append(f"%{q}%")
        order = "messages DESC" if sort == "messages" else "last_ts DESC"
        rows = conn.execute(
            f"SELECT * FROM dash_conversations WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ? OFFSET ?",
            [*params, limit, offset],
        )
        return [_conversation(row) for row in rows]

    @app.get("/api/conversations/{conv_id}", response_model=ConversationDetail)
    def conversation_detail(conn: Db, conv_id: int) -> ConversationDetail:
        """Everything about one conversation: card, monthly activity, reply times, summaries, threads."""
        row = conn.execute("SELECT * FROM dash_conversations WHERE conv_id = ?", (conv_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "No such conversation")
        return ConversationDetail(
            conversation=_conversation(row),
            activity=activity(conn, "month", conv_id),
            response_times=response_times(conn, conv_id),
            months=month_summaries(conn, conv_id, limit=500),
            threads=recent_threads(conn, conv_id, limit=20),
        )

    @app.get("/api/summaries", response_model=list[MonthSummary])
    def month_summaries(
        conn: Db,
        conv_id: int | None = None,
        period: Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}$", description="YYYY-MM")] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> list[MonthSummary]:
        """Monthly conversation summaries, newest first."""
        where: list[str] = ["1 = 1"]
        params: list[Any] = []
        if conv_id is not None:
            where.append("s.conv_id = ?")
            params.append(conv_id)
        if period:
            where.append("s.period = ?")
            params.append(period)
        rows = conn.execute(
            "SELECT s.*, c.title FROM dash_month_summaries s JOIN dash_conversations c USING (conv_id) "
            f"WHERE {' AND '.join(where)} ORDER BY s.period DESC, s.messages DESC LIMIT ?",
            [*params, limit],
        )
        return [_month_summary(row) for row in rows]

    @app.get("/api/topics", response_model=list[TopicPoint])
    def topics(
        conn: Db,
        granularity: Literal["month", "quarter", "year"] = "month",
        conv_id: int | None = None,
    ) -> list[TopicPoint]:
        """Topics over time: summarized messages attributed to each topic per period."""
        where, params = ("WHERE conv_id = ?", [conv_id]) if conv_id is not None else ("", [])
        rows = conn.execute(
            f"SELECT {_TOPIC_PERIOD_SQL[granularity]} AS period, topic, ROUND(SUM(messages), 1) AS messages "
            f"FROM dash_topics {where} GROUP BY 1, 2 ORDER BY 1, 3 DESC",
            params,
        )
        return [TopicPoint(**dict(row)) for row in rows]

    @app.get("/api/threads/recent", response_model=list[Thread])
    def recent_threads(
        conn: Db, conv_id: int | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 20
    ) -> list[Thread]:
        """Recent exchanges with a short title and summary, newest first."""
        where, params = ("WHERE t.conv_id = ?", [conv_id]) if conv_id is not None else ("", [])
        rows = conn.execute(
            "SELECT t.thread_id, t.conv_id, c.title AS conversation, t.title, t.summary, t.start_ts, t.end_ts, "
            f"t.messages FROM dash_threads t JOIN dash_conversations c USING (conv_id) {where} "
            "ORDER BY t.end_ts DESC LIMIT ?",
            [*params, limit],
        )
        return [Thread(**dict(row)) for row in rows]

    @app.get("/api/search", response_model=list[SearchHit])
    async def search(q: Annotated[str, Query(min_length=1, max_length=2000)],
                     k: Annotated[int, Query(ge=1, le=50)] = 8) -> list[SearchHit]:
        """Retrieve the conversation windows most relevant to `q` (no model generation)."""
        rag = engine()
        try:
            result = rag.search(q, top_k=k)
        except HostUnavailable as exc:
            raise HTTPException(503, "The embedding model host is not reachable.") from exc
        titles = dict(rag.app.execute("SELECT conv_id, title FROM conversations").fetchall())
        return [
            SearchHit(
                chunk_id=hit.chunk.chunk_id, conv_id=hit.chunk.conv_id,
                conversation=titles.get(hit.chunk.conv_id, ""), start_ts=hit.chunk.start_ts,
                end_ts=hit.chunk.end_ts, messages=hit.chunk.n_messages, score=round(hit.score, 4),
                text=hit.chunk.text,
            )
            for hit in result.hits
        ]

    @app.post("/api/ask", response_model=AskResponse)
    async def ask(request: AskRequest) -> AskResponse:
        """Answer a question from the messages, citing the specific messages used.

        `status` is "not_found" when nothing relevant was retrieved or the model judged the
        excerpts insufficient; the UI should show that plainly rather than as an error.
        """
        try:
            history = [Turn(turn.question, turn.answer) for turn in request.history]
            answer = engine().ask(request.question, history=history)
        except HostUnavailable as exc:
            raise HTTPException(503, "The model host is not reachable.") from exc
        except LLMError as exc:
            raise HTTPException(502, f"The model call failed ({type(exc).__name__}).") from exc
        return AskResponse(
            status=answer.status,  # type: ignore[arg-type]
            answer=answer.text,
            citations=[
                Citation(msg_id=c.msg_id, ts=c.ts, when=c.when, sender=c.sender,
                         conversation=c.conversation, text=c.text)
                for c in answer.citations
            ],
            asked=answer.question,
        )

    app.include_router(explore.router)  # the Explore screens: timelines, rhythms, moments, the map
    app.include_router(rhythms.router)  # Explore, Rhythms: when you text, silences, marathons
    app.include_router(word_trends.router)  # Explore, Word trends: any word over time
    app.include_router(style.router)  # Explore, Style: length, bursts, questions, photos
    app.include_router(year_review.router)  # Explore, Year in review
    app.include_router(media.router)  # Photos: the gallery of photos, videos and voice messages

    # Last, so every /api route and /docs is matched first: everything else is the page.
    app.mount("/", DashboardFiles(directory=STATIC_DIR, html=True), name="dashboard")
    return app
