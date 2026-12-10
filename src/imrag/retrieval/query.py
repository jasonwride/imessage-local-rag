"""Read "who" and "when" out of a question, without a model.

    "What did Maya and I plan for dinner in March 2024?"
        -> people: Maya Patel -> conversations she is in
        -> dates:  2024-03-01 .. 2024-03-31

The result is a metadata `Filter`. How strictly it is applied (hard filter,
soft boost, or ignored) is a retrieval setting chosen by the eval, because a
date in a question can also mean when something *happens* rather than when
it was *discussed*.
"""

from __future__ import annotations

import calendar
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from imrag.index.store import Filter

_MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
_MONTHS.update({name.lower(): i for i, name in enumerate(calendar.month_abbr) if name})
_MONTHS["sept"] = 9
_MONTH_PATTERN = "|".join(sorted(_MONTHS, key=len, reverse=True))

# First names that are also ordinary words: only treated as a person when the
# question uses them mid-sentence with a capital letter.
_AMBIGUOUS_NAMES = frozenset(
    ["will", "may", "mark", "grace", "hope", "art", "bill", "rose", "summer", "april", "june", "august", "joy", "faith", "dawn", "chase", "drew", "guy", "pat", "sue", "ray", "rob", "ginger", "holly", "ivy", "penny", "miles", "frank", "earl", "dean"]
)

_MONTH_YEAR = re.compile(rf"\b({_MONTH_PATTERN})\.?,?\s+(?:of\s+)?(\d{{4}})\b", re.IGNORECASE)
_MONTH_DAY = re.compile(
    rf"\b({_MONTH_PATTERN})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b", re.IGNORECASE
)
_YEAR = re.compile(r"\b(?:in|during|from|of|since)\s+((?:19|20)\d{2})\b", re.IGNORECASE)
_MONTH_ONLY = re.compile(rf"\b(?:in|during|last|this)\s+({_MONTH_PATTERN})\b", re.IGNORECASE)
_AGO = re.compile(r"\b(\d+|a|an|one|two|three|few|couple(?:\s+of)?)\s+(day|week|month|year)s?\s+ago\b", re.IGNORECASE)
_RELATIVE = re.compile(r"\b(today|yesterday|(?:this|last|past)\s+(?:week|month|year|weekend))\b", re.IGNORECASE)
_NUMBER_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "few": 3, "couple": 2, "couple of": 2}


@dataclass(frozen=True)
class ParsedQuery:
    question: str
    people: tuple[str, ...] = ()  # display names recognised in the question
    conv_ids: frozenset[int] | None = None
    start_ts: int | None = None
    end_ts: int | None = None
    notes: tuple[str, ...] = field(default=())  # how each filter was derived (for debugging)

    @property
    def filter(self) -> Filter:
        return Filter(self.conv_ids, self.start_ts, self.end_ts)

    @property
    def has_filter(self) -> bool:
        return not self.filter.is_empty


def _range(start: date, end: date, tz: ZoneInfo) -> tuple[int, int]:
    """Unix range covering local days start..end inclusive."""
    first = datetime(start.year, start.month, start.day, tzinfo=tz)
    last = datetime(end.year, end.month, end.day, tzinfo=tz) + timedelta(days=1)
    return int(first.timestamp()), int(last.timestamp()) - 1


def _month_range(year: int, month: int, tz: ZoneInfo) -> tuple[int, int]:
    return _range(date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1]), tz)


def parse_dates(question: str, now: datetime) -> tuple[int, int, str] | None:
    """Find one date expression. Returns (start_ts, end_ts, description) or None."""
    tz = now.tzinfo if isinstance(now.tzinfo, ZoneInfo) else ZoneInfo("UTC")
    today = now.date()

    if match := _MONTH_YEAR.search(question):
        month, year = _MONTHS[match.group(1).lower()], int(match.group(2))
        return (*_month_range(year, month, tz), f"month {year}-{month:02d}")

    if match := _MONTH_DAY.search(question):
        month, day = _MONTHS[match.group(1).lower()], int(match.group(2))
        year = int(match.group(3)) if match.group(3) else today.year
        try:
            target = date(year, month, day)
        except ValueError:
            target = None
        if target is not None:
            if not match.group(3) and target > today:  # "March 5" with no year: the most recent one
                target = date(year - 1, month, day)
            return (*_range(target, target, tz), f"day {target.isoformat()}")

    if match := _YEAR.search(question):
        year = int(match.group(1))
        return (*_range(date(year, 1, 1), date(year, 12, 31), tz), f"year {year}")

    if match := _MONTH_ONLY.search(question):
        month = _MONTHS[match.group(1).lower()]
        year = today.year if month <= today.month else today.year - 1
        return (*_month_range(year, month, tz), f"month {year}-{month:02d} (year inferred)")

    if match := _AGO.search(question):
        count = _NUMBER_WORDS.get(match.group(1).lower()) or int(match.group(1))
        unit = match.group(2).lower()
        days = {"day": 1, "week": 7, "month": 30, "year": 365}[unit] * count
        slack = {"day": 1, "week": 4, "month": 16, "year": 190}[unit]  # "3 weeks ago" is approximate
        centre = today - timedelta(days=days)
        return (*_range(centre - timedelta(days=slack), centre + timedelta(days=slack), tz), f"{count} {unit}(s) ago")

    if match := _RELATIVE.search(question):
        phrase = " ".join(match.group(1).lower().split())
        if phrase == "today":
            return (*_range(today, today, tz), "today")
        if phrase == "yesterday":
            yesterday = today - timedelta(days=1)
            return (*_range(yesterday, yesterday, tz), "yesterday")
        which, unit = phrase.split()
        if unit == "week":
            monday = today - timedelta(days=today.weekday())
            start = monday if which == "this" else monday - timedelta(days=7)
            end = today if which == "this" else start + timedelta(days=6)
        elif unit == "weekend":
            saturday = today - timedelta(days=(today.weekday() - 5) % 7)  # most recent Saturday
            if which != "this" and today.weekday() >= 5:  # asked on a weekend: "last" is the one before
                saturday -= timedelta(days=7)
            start, end = saturday, saturday + timedelta(days=1)
        elif unit == "month":
            if which == "this":
                start, end = today.replace(day=1), today
            else:
                end = today.replace(day=1) - timedelta(days=1)
                start = end.replace(day=1)
        else:  # year
            year = today.year if which == "this" else today.year - 1
            start, end = date(year, 1, 1), (today if which == "this" else date(year, 12, 31))
        return (*_range(start, end, tz), phrase)
    return None


def _mentions(question: str, name: str, *, first_name_only: bool) -> bool:
    """Whole-word match. Bare first names must be capitalised; ambiguous ones not sentence-initial."""
    flags = 0 if first_name_only else re.IGNORECASE
    for match in re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", question, flags):
        if first_name_only and name.lower() in _AMBIGUOUS_NAMES and match.start() == 0:
            continue
        return True
    return False


def parse_people(question: str, conn: sqlite3.Connection) -> tuple[tuple[str, ...], frozenset[int] | None, list[str]]:
    """Recognise contact names and group titles; return the conversations they point to."""
    conv_ids: set[int] = set()
    people: list[str] = []
    notes: list[str] = []

    for person_id, name in conn.execute("SELECT person_id, display_name FROM people WHERE is_resolved = 1"):
        parts = name.split()
        if not parts or len(parts[0]) < 3:
            continue
        matched = _mentions(question, name, first_name_only=False) or _mentions(
            question, parts[0], first_name_only=True
        )
        if not matched:
            continue
        people.append(name)
        rows = conn.execute(
            "SELECT conv_id FROM conversation_members WHERE person_id = ?", (person_id,)
        ).fetchall()
        conv_ids.update(row[0] for row in rows)
        notes.append(f"person -> {len(rows)} conversation(s)")

    for conv_id, title in conn.execute("SELECT conv_id, title FROM conversations WHERE kind = 'group'"):
        if title.startswith("Group") or len(title) < 4:
            continue  # auto-generated titles are member lists, already handled as people
        if _mentions(question, title, first_name_only=False):
            # Naming a group is more specific than naming its members.
            return tuple(people), frozenset({conv_id}), [*notes, "group title -> 1 conversation"]

    return tuple(people), (frozenset(conv_ids) if conv_ids else None), notes


def parse_query(question: str, conn: sqlite3.Connection, now: datetime) -> ParsedQuery:
    people, conv_ids, notes = parse_people(question, conn)
    dates = parse_dates(question, now)
    start_ts = end_ts = None
    if dates is not None:
        start_ts, end_ts, description = dates
        notes.append(f"date -> {description}")
    return ParsedQuery(question, people, conv_ids, start_ts, end_ts, tuple(notes))
