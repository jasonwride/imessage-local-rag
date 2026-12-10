"""What gets summarized: units of work and the exact prompt for each.

Leaf units are built straight from messages:
    month        one conversation, one calendar month (when it fits in one prompt)
    month_part   one slice of a month that is too long for one prompt
    thread       one recent exchange (for the dashboard's "recent threads")

Dependent units are built from finished summaries:
    month        the merge of a long month's parts
    contact      a profile of the whole conversation, from its monthly summaries

A unit carries its full prompt, so its `input_hash` changes exactly when
the text the model would see changes — which is what makes the cache safe.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from imrag.chunking.render import (
    ChunkMessage,
    Conversation,
    caption_texts,
    load_conversations,
    load_messages,
)
from imrag.chunking.strategies import split_sessions
from imrag.summarize import prompts

_MAX_MESSAGE_CHARS = 1500  # a single enormous message is cut for summarization


@dataclass(frozen=True)
class SummarySettings:
    prompt_version: str
    my_name: str
    topics: tuple[str, ...]
    min_messages: int
    max_input_chars: int
    thread_days: int
    thread_gap_minutes: int
    thread_min_messages: int
    captions: str | None = None  # same as ChunkSettings.captions: photos read as "[photo: ...]" when set

    @classmethod
    def from_config(cls, section: dict[str, Any], my_name: str) -> SummarySettings:
        return cls(
            prompt_version=str(section.get("prompt_version", prompts.PROMPT_VERSION)),
            my_name=my_name,
            topics=tuple(section.get("topics", prompts.DEFAULT_TOPICS)),
            min_messages=int(section.get("min_messages", 6)),
            max_input_chars=int(section.get("max_input_chars", 14000)),
            thread_days=int(section.get("thread_days", 60)),
            thread_gap_minutes=int(section.get("thread_gap_minutes", 180)),
            thread_min_messages=int(section.get("thread_min_messages", 6)),
        )


@dataclass(frozen=True)
class Unit:
    kind: str  # month | month_part | thread | contact
    unit_key: str
    conv_id: int
    period: str | None
    start_ts: int
    end_ts: int
    n_messages: int
    prompt: str
    schema: dict[str, Any]

    @property
    def input_hash(self) -> str:
        return hashlib.sha1(self.prompt.encode("utf-8")).hexdigest()


def conversation_title(conv: Conversation) -> str:
    if conv.kind == "group":
        people = ", ".join(conv.members[:6]) + (", ..." if len(conv.members) > 6 else "")
        return f"group chat {conv.title} ({people})"
    return f"chat with {conv.title}"


def render_lines(messages: Sequence[ChunkMessage], tz: ZoneInfo) -> list[str]:
    """'## Tue Mar 5' day headers followed by 'Speaker: text' lines."""
    lines: list[str] = []
    current_day = ""
    for message in messages:
        day = datetime.fromtimestamp(message.ts, tz).strftime("%a %b %-d")
        if day != current_day:
            lines.append(f"## {day}")
            current_day = day
        body = message.body
        if len(body) > _MAX_MESSAGE_CHARS:
            body = body[:_MAX_MESSAGE_CHARS] + " [...]"
        lines.append(f"{message.speaker}: {body}")
    return lines


def split_parts(messages: Sequence[ChunkMessage], tz: ZoneInfo, max_chars: int) -> list[list[ChunkMessage]]:
    """Cut a month into consecutive slices whose rendered text fits in `max_chars`."""
    parts: list[list[ChunkMessage]] = [[]]
    size = 0
    for message in messages:
        cost = len(message.speaker) + 3 + min(len(message.body), _MAX_MESSAGE_CHARS + 6)
        if parts[-1] and size + cost > max_chars:
            parts.append([])
            size = 0
        parts[-1].append(message)
        size += cost
    return parts


def leaf_units(conn: sqlite3.Connection, settings: SummarySettings, tz: ZoneInfo) -> Iterator[Unit]:
    """Every month / month_part / thread unit, derived from the messages in app.db."""
    latest = conn.execute("SELECT MAX(ts) FROM messages").fetchone()[0] or 0
    thread_cutoff = latest - settings.thread_days * 86_400

    captions = caption_texts(conn, settings.captions) if settings.captions else None
    for conv in load_conversations(conn):
        messages = load_messages(conn, conv, my_name=settings.my_name, captions=captions)
        title = conversation_title(conv)

        by_month: dict[str, list[ChunkMessage]] = {}
        for message in messages:
            by_month.setdefault(datetime.fromtimestamp(message.ts, tz).strftime("%Y-%m"), []).append(message)
        for period, month_messages in by_month.items():
            if len(month_messages) < settings.min_messages:
                continue
            label = datetime.fromtimestamp(month_messages[0].ts, tz).strftime("%B %Y")
            parts = split_parts(month_messages, tz, settings.max_input_chars)
            for index, part in enumerate(parts):
                single = len(parts) == 1
                yield Unit(
                    kind="month" if single else "month_part",
                    unit_key=f"conv:{conv.conv_id}:{period}" + ("" if single else f":part:{index}"),
                    conv_id=conv.conv_id,
                    period=period,
                    start_ts=part[0].ts,
                    end_ts=part[-1].ts,
                    n_messages=len(part),
                    prompt=prompts.month_prompt(
                        title=title, period=label,
                        part="" if single else f" (part {index + 1} of {len(parts)})",
                        body="\n".join(render_lines(part, tz)), topics=settings.topics,
                    ),
                    schema=prompts.MONTH_SCHEMA,
                )

        recent = [m for m in messages if m.ts >= thread_cutoff]
        for session in split_sessions(recent, settings.thread_gap_minutes * 60):
            if len(session) < settings.thread_min_messages:
                continue
            body = "\n".join(render_lines(session, tz))[: settings.max_input_chars]
            yield Unit(
                kind="thread",
                unit_key=f"thread:{conv.conv_id}:{session[0].ts}",
                conv_id=conv.conv_id,
                period=datetime.fromtimestamp(session[0].ts, tz).strftime("%Y-%m"),
                start_ts=session[0].ts,
                end_ts=session[-1].ts,
                n_messages=len(session),
                prompt=prompts.thread_prompt(
                    title=title, day=datetime.fromtimestamp(session[0].ts, tz).strftime("%A, %B %-d, %Y"),
                    body=body,
                ),
                schema=prompts.THREAD_SCHEMA,
            )


def merge_unit(
    conv: Conversation, period: str, parts: Sequence[tuple[dict[str, Any], int, int, int]],
    settings: SummarySettings,
) -> Unit:
    """The month summary of a long month, from its finished part summaries.

    `parts` is [(part output, start_ts, end_ts, n_messages)] in order.
    """
    body = "\n".join(
        f"Part {i + 1}: {output.get('summary', '')} Highlights: {json.dumps(output.get('highlights', []))}"
        for i, (output, _, _, _) in enumerate(parts)
    )
    year, month = period.split("-")
    label = datetime(int(year), int(month), 1).strftime("%B %Y")
    return Unit(
        kind="month",
        unit_key=f"conv:{conv.conv_id}:{period}",
        conv_id=conv.conv_id,
        period=period,
        start_ts=parts[0][1],
        end_ts=parts[-1][2],
        n_messages=sum(part[3] for part in parts),
        prompt=prompts.merge_prompt(
            title=conversation_title(conv), period=label, body=body, topics=settings.topics
        ),
        schema=prompts.MONTH_SCHEMA,
    )


def contact_unit(
    conv: Conversation, months: Sequence[tuple[str, dict[str, Any], int, int, int]],
    settings: SummarySettings,
) -> Unit:
    """A profile of the whole conversation, from its monthly summaries.

    `months` is [(period, month output, start_ts, end_ts, n_messages)], oldest first.
    If everything does not fit, highlights are dropped first, then the oldest months.
    """
    def entries(with_highlights: bool) -> list[str]:
        out = []
        for period, output, *_ in months:
            line = f"{period}: {output.get('summary', '')}"
            if with_highlights and output.get("highlights"):
                line += " Highlights: " + "; ".join(str(h) for h in output["highlights"])
            out.append(line)
        return out

    lines = entries(with_highlights=True)
    if sum(map(len, lines)) > settings.max_input_chars:
        lines = entries(with_highlights=False)
    while len(lines) > 1 and sum(map(len, lines)) > settings.max_input_chars:
        lines.pop(0)
    return Unit(
        kind="contact",
        unit_key=f"conv:{conv.conv_id}",
        conv_id=conv.conv_id,
        period=None,
        start_ts=months[0][2],
        end_ts=months[-1][3],
        n_messages=sum(month[4] for month in months),
        prompt=prompts.contact_prompt(
            title=conversation_title(conv), body="\n".join(lines), topics=settings.topics
        ),
        schema=prompts.CONTACT_SCHEMA,
    )
