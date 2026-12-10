"""Versioned prompts and output schemas for the summarization pipeline.

Results are cached per (model, prompt version, input). If you change the
wording of a prompt, bump PROMPT_VERSION (and `[summarize].prompt_version`
in config.toml): old summaries stay in the cache and new ones are generated
alongside them, never mixed.
"""

from __future__ import annotations

from typing import Any

PROMPT_VERSION = "v1"

DEFAULT_TOPICS = (
    "plans and logistics", "work and career", "school", "family", "relationships and dating",
    "friends and social life", "health and wellbeing", "money", "travel", "food",
    "entertainment", "sports and fitness", "technology", "home and housing", "shopping", "pets",
    "news and politics", "faith", "humor and banter", "emotional support", "other",
)
TONES = ("warm", "playful", "neutral", "practical", "tense", "sad", "excited")

SYSTEM = (
    'You summarize a text message conversation for the owner of the phone, who appears as "{me}". '
    "Use only what the messages say; never add facts, names or numbers that are not there. "
    "Write to the owner as \"you\". Reply with JSON only."
)


def month_prompt(*, title: str, period: str, part: str, body: str, topics: tuple[str, ...]) -> str:
    return f"""Conversation: {title}
Period: {period}{part}

Messages:
{body}

Write a JSON object with:
- "summary": 2 to 4 sentences on what was discussed and what happened. Concrete and specific; no filler.
- "highlights": up to 5 specific plans, decisions, events or facts worth remembering, each a short \
sentence, with its date when the messages make it clear. Use an empty list if there are none.
- "topics": 1 to 4 labels chosen only from this list: {", ".join(topics)}.
- "tone": one of: {", ".join(TONES)}."""


def merge_prompt(*, title: str, period: str, body: str, topics: tuple[str, ...]) -> str:
    return f"""Conversation: {title}
Period: {period}

The month was long, so it was summarized in parts. Here are the part summaries, in order:
{body}

Combine them into one JSON object for the whole month with:
- "summary": 2 to 4 sentences covering the month.
- "highlights": the up to 5 most important highlights from the parts, kept specific.
- "topics": 1 to 4 labels chosen only from this list: {", ".join(topics)}.
- "tone": one of: {", ".join(TONES)}."""


def contact_prompt(*, title: str, body: str, topics: tuple[str, ...]) -> str:
    return f"""Conversation: {title}

Here are summaries of this conversation month by month, oldest first:
{body}

Write a JSON object describing the conversation as a whole:
- "summary": 3 to 5 sentences: what you and they usually talk about, notable events, and how it \
has changed over time.
- "recent": 1 or 2 sentences on the most recent months.
- "topics": the 1 to 5 most common labels, chosen only from this list: {", ".join(topics)}."""


def thread_prompt(*, title: str, day: str, body: str) -> str:
    return f"""Conversation: {title}
Date: {day}

Messages:
{body}

Write a JSON object with:
- "title": at most 8 words naming what this exchange was about.
- "summary": 1 or 2 sentences on what was said or decided."""


def _strings(max_items: int | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "array", "items": {"type": "string"}}
    if max_items:
        schema["maxItems"] = max_items
    return schema


MONTH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "highlights": _strings(5),
        "topics": _strings(4),
        "tone": {"type": "string", "enum": list(TONES)},
    },
    "required": ["summary", "highlights", "topics", "tone"],
}
CONTACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"summary": {"type": "string"}, "recent": {"type": "string"}, "topics": _strings(5)},
    "required": ["summary", "recent", "topics"],
}
THREAD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "summary": {"type": "string"}},
    "required": ["title", "summary"],
}
