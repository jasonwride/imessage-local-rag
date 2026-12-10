"""Precompute the dashboard tables (dash_*) from messages and finished summaries.

One pass over the messages, in Python, grouped by conversation: daily and
hourly counts, reply times, streaks. Summaries, topics and threads are read
from the summarization queue's finished jobs. The whole build is one
transaction that replaces the previous tables, so a reader never sees a
half-built state. It needs no model and takes seconds.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from imrag.chunking.render import resolve_timezone
from imrag.config import Config
from imrag.dashboard import explore_build, rhythms, style
from imrag.dashboard.stats import longest_streak, percentile
from imrag.db import open_app_db

REPLY_WINDOW_S = 24 * 3600  # a later message is a new conversation, not a reply
DASH_TABLES = (
    "dash_meta", "dash_daily", "dash_hourly", "dash_response_times", "dash_conversations",
    "dash_month_summaries", "dash_topics", "dash_threads",
    "dash_who_starts", "dash_reply_years", "dash_reactors", "dash_top_reacted",
    "dash_word_scopes", "dash_words",
    "dash_rhythm_hours", "dash_rhythm_years", "dash_silences", "dash_marathons", "dash_style",
)


def _reply_stats(deltas: list[int]) -> tuple[int | None, int | None, int]:
    deltas.sort()
    return percentile(deltas, 0.5), percentile(deltas, 0.9), len(deltas)


def _build_activity(conn: sqlite3.Connection, tz: ZoneInfo) -> dict[str, Any]:
    """Fill dash_daily, dash_hourly, dash_response_times and the count part of dash_conversations."""
    conversations = {
        row[0]: (row[1], row[2]) for row in conn.execute("SELECT conv_id, title, kind FROM conversations")
    }
    members: dict[int, list[str]] = defaultdict(list)
    for conv_id, name in conn.execute(
        "SELECT m.conv_id, p.display_name FROM conversation_members m JOIN people p USING (person_id) "
        "ORDER BY p.display_name"
    ):
        members[conv_id].append(name)
    attachments = dict(conn.execute(
        "SELECT m.conv_id, COUNT(*) FROM attachments a JOIN messages m ON m.guid = a.msg_guid GROUP BY m.conv_id"
    ).fetchall())
    reactions: dict[int, list[int]] = defaultdict(lambda: [0, 0])  # conv -> [given, received]
    for conv_id, is_from_me, n in conn.execute(
        "SELECT m.conv_id, r.is_from_me, COUNT(*) FROM current_reactions r JOIN messages m ON m.guid = r.target_guid "
        "GROUP BY m.conv_id, r.is_from_me"
    ):
        reactions[conv_id][0 if is_from_me else 1] = n

    all_days: set[date] = set()
    totals = Counter[str]()
    cursor = conn.execute(
        "SELECT conv_id, ts, is_from_me FROM messages WHERE kind IN ('text', 'attachment') AND conv_id IS NOT NULL "
        "ORDER BY conv_id, ts, msg_id"
    )

    def flush(conv_id: int, rows: list[tuple[int, int]]) -> None:
        title, kind = conversations[conv_id]
        daily: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        hourly: dict[tuple[int, int], list[int]] = defaultdict(lambda: [0, 0])
        replies: dict[str, tuple[list[int], list[int]]] = defaultdict(lambda: ([], []))
        days: set[date] = set()
        previous: tuple[int, int] | None = None
        for ts, is_from_me in rows:
            local = datetime.fromtimestamp(ts, tz)
            column = 0 if is_from_me else 1
            daily[local.strftime("%Y-%m-%d")][column] += 1
            hourly[(local.weekday(), local.hour)][column] += 1
            days.add(local.date())
            if kind == "direct" and previous is not None and previous[1] != is_from_me:
                delta = ts - previous[0]
                if 0 <= delta <= REPLY_WINDOW_S:
                    for period in (local.strftime("%Y-%m"), "all"):
                        replies[period][0 if is_from_me else 1].append(delta)
            previous = (ts, is_from_me)

        conn.executemany(
            "INSERT INTO dash_daily(day, conv_id, sent, received) VALUES (?, ?, ?, ?)",
            [(day, conv_id, sent, received) for day, (sent, received) in daily.items()],
        )
        conn.executemany(
            "INSERT INTO dash_hourly(dow, hour, conv_id, sent, received) VALUES (?, ?, ?, ?, ?)",
            [(dow, hour, conv_id, sent, received) for (dow, hour), (sent, received) in hourly.items()],
        )
        conn.executemany(
            "INSERT INTO dash_response_times VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(conv_id, period, *_reply_stats(mine), *_reply_stats(theirs)) for period, (mine, theirs) in replies.items()],
        )
        sent = sum(1 for _, is_from_me in rows if is_from_me)
        conn.execute(
            "INSERT INTO dash_conversations (conv_id, title, kind, members, messages, sent, received, attachments, "
            "reactions_given, reactions_received, first_ts, last_ts, active_days, longest_streak, profile, top_topics) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, '[]')",
            (conv_id, title, kind, json.dumps(members.get(conv_id, []), ensure_ascii=False), len(rows), sent,
             len(rows) - sent, attachments.get(conv_id, 0), reactions[conv_id][0], reactions[conv_id][1],
             rows[0][0], rows[-1][0], len(days), longest_streak(days)),
        )
        all_days.update(days)
        totals["messages"] += len(rows)
        totals["sent"] += sent
        totals["conversations"] += 1

    current: int | None = None
    batch: list[tuple[int, int]] = []
    for conv_id, ts, is_from_me in cursor.fetchall():
        if conv_id != current:
            if current is not None and batch:
                flush(current, batch)
            current, batch = conv_id, []
        batch.append((ts, is_from_me))
    if current is not None and batch:
        flush(current, batch)

    return {
        "messages": totals["messages"],
        "sent": totals["sent"],
        "received": totals["messages"] - totals["sent"],
        "conversations": totals["conversations"],
        "active_days": len(all_days),
        "longest_streak": longest_streak(all_days),
    }


def _build_summaries(conn: sqlite3.Connection) -> dict[str, Any]:
    """Fill the summary-derived tables from finished summarization jobs."""
    def finished(kind: str) -> list[sqlite3.Row]:
        return list(conn.execute(
            "SELECT j.conv_id, j.period, j.start_ts, j.end_ts, j.n_messages, s.output FROM summary_jobs j "
            "JOIN summaries s ON s.cache_key = j.result_key WHERE j.status = 'done' AND j.kind = ? "
            "ORDER BY j.conv_id, j.period, j.start_ts",
            (kind,),
        ))

    topic_totals: dict[int, Counter[str]] = defaultdict(Counter)
    months = finished("month")
    for conv_id, period, _, _, n_messages, raw in months:
        output = json.loads(raw)
        topics = output.get("topics") or ["other"]
        conn.execute(
            "INSERT INTO dash_month_summaries VALUES (?, ?, ?, ?, ?, ?, ?)",
            (conv_id, period, n_messages, output.get("summary", ""),
             json.dumps(output.get("highlights", []), ensure_ascii=False),
             json.dumps(topics, ensure_ascii=False), output.get("tone", "neutral")),
        )
        share = n_messages / len(topics)
        for topic in topics:
            conn.execute(
                "INSERT INTO dash_topics(period, topic, conv_id, messages) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(period, topic, conv_id) DO UPDATE SET messages = messages + excluded.messages",
                (period, topic, conv_id, share),
            )
            topic_totals[conv_id][topic] += share

    for conv_id, counts in topic_totals.items():
        top = [{"topic": topic, "messages": round(n)} for topic, n in counts.most_common(6)]
        conn.execute(
            "UPDATE dash_conversations SET top_topics = ? WHERE conv_id = ?",
            (json.dumps(top, ensure_ascii=False), conv_id),
        )
    profiles = finished("contact")
    for conv_id, _, _, _, _, raw in profiles:
        conn.execute("UPDATE dash_conversations SET profile = ? WHERE conv_id = ?", (raw, conv_id))
    threads = finished("thread")
    for conv_id, _, start_ts, end_ts, n_messages, raw in threads:
        output = json.loads(raw)
        conn.execute(
            "INSERT INTO dash_threads(conv_id, start_ts, end_ts, messages, title, summary) VALUES (?, ?, ?, ?, ?, ?)",
            (conv_id, start_ts, end_ts, n_messages, output.get("title", ""), output.get("summary", "")),
        )

    eligible = conn.execute(
        "SELECT COUNT(DISTINCT conv_id || ':' || period) FROM summary_jobs WHERE kind IN ('month', 'month_part')"
    ).fetchone()[0]
    model = conn.execute(
        "SELECT model, prompt_version FROM summary_jobs WHERE status = 'done' GROUP BY 1, 2 ORDER BY COUNT(*) DESC LIMIT 1"
    ).fetchone()
    return {
        "month_summaries": len(months),
        "months_eligible": eligible,
        "profiles": len(profiles),
        "threads": len(threads),
        "model": model[0] if model else None,
        "prompt_version": model[1] if model else None,
    }


def timed[T](seconds: dict[str, float], name: str, build: Callable[..., T], *args: Any) -> T:
    """Run one part of the build and record how long it took in `seconds[name]`."""
    start = time.time()
    result = build(*args)
    seconds[name] = round(time.time() - start, 2)
    return result


def build_dashboard(cfg: Config) -> dict[str, Any]:
    """Rebuild every dash_* table. Returns aggregate stats (also stored in dash_meta)."""
    started = time.time()
    seconds: dict[str, float] = {}  # build time per part, so a slow addition shows up
    conn = open_app_db(cfg.paths.app_db)
    store = explore_build.open_index_if_built(cfg)  # before the transaction (see its docstring)
    try:
        tz = resolve_timezone(conn, str(cfg.section("chunking").get("timezone", "auto")))
        with conn:
            for table in DASH_TABLES:
                conn.execute(f"DELETE FROM {table}")
            totals = timed(seconds, "activity", _build_activity, conn, tz)
            summaries = timed(seconds, "summaries", _build_summaries, conn)
            direct = timed(seconds, "direct_load", explore_build.direct_messages, conn)
            explore = {
                "who_starts": timed(seconds, "who_starts", explore_build.build_who_starts, conn, direct, tz),
                "reply_years": timed(seconds, "reply_years", explore_build.build_reply_years, conn, direct, tz),
                "reactions": timed(seconds, "reactions", explore_build.build_reactions, conn),
                "words": timed(seconds, "words", explore_build.build_words, conn, tz),
                "rhythms": timed(seconds, "rhythms", rhythms.build_rhythms, conn, tz),
                "style": timed(seconds, "style", style.build_style, conn, tz),
                "map": timed(seconds, "map", explore_build.build_map, conn, store),
            }
            first_ts, last_ts = conn.execute(
                "SELECT MIN(first_ts), MAX(last_ts) FROM dash_conversations"
            ).fetchone()
            meta: dict[str, Any] = {
                "built_at": int(time.time()),
                "timezone": tz.key,
                "my_name": str(cfg.section("ingest").get("my_name", "Me")),
                "totals": {**totals, "first_ts": first_ts, "last_ts": last_ts},
                "summaries": summaries,
                "explore": explore,
            }
            conn.executemany(
                "INSERT INTO dash_meta(key, value) VALUES (?, ?)",
                [(key, json.dumps(value)) for key, value in meta.items()],
            )
        return {**meta, "seconds": round(time.time() - started, 2), "seconds_by_part": seconds}
    finally:
        if store is not None:
            store.close()
        conn.close()
