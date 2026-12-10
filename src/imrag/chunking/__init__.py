"""Chunking: conversation windows built from time gaps and speaker turns.

`ChunkSettings.chunker_id` identifies a strategy plus its exact parameters
(and the render format and timezone). It is part of the index id, so
changing any of them builds a new index instead of mixing chunk styles.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

from imrag.chunking.render import (
    RENDER_VERSION,
    Conversation,
    caption_texts,
    load_conversations,
    load_messages,
    load_reactions,
    resolve_timezone,
)
from imrag.chunking.strategies import STRATEGIES, Chunk
from imrag.config import Config, ConfigError

__all__ = ["Chunk", "ChunkSettings", "Conversation", "caption_source", "chunk_all", "chunk_settings"]


@dataclass(frozen=True)
class ChunkSettings:
    strategy: str
    params: dict[str, Any]
    timezone: str
    my_name: str
    reactions: bool
    captions: str | None = None  # "<captioner model>|<prompt version>" when photos are captioned, else None

    @property
    def chunker_id(self) -> str:
        fields: dict[str, Any] = {
            "strategy": self.strategy, "params": self.params, "tz": self.timezone,
            "me": self.my_name, "reactions": self.reactions, "render": RENDER_VERSION,
        }
        if self.captions:  # only when on, so existing index ids do not change
            fields["captions"] = self.captions
        payload = json.dumps(fields, sort_keys=True)
        return f"{self.strategy}-{hashlib.sha1(payload.encode()).hexdigest()[:8]}"

    def manifest(self) -> dict[str, Any]:
        """The settings as recorded in an index. `captions` appears only when on,
        so indexes built before captions existed keep their id and still open."""
        out: dict[str, Any] = {
            "strategy": self.strategy, "params": self.params, "timezone": self.timezone,
            "my_name": self.my_name, "reactions": self.reactions,
        }
        if self.captions:
            out["captions"] = self.captions
        return out


def chunk_settings(cfg: Config, tz: ZoneInfo) -> ChunkSettings:
    section = cfg.section("chunking")
    strategy = str(section.get("strategy", "gap_window"))
    if strategy not in STRATEGIES:
        raise ConfigError(f"[chunking].strategy = {strategy!r}; expected one of {sorted(STRATEGIES)}")
    return ChunkSettings(
        strategy=strategy,
        params=dict(section.get(strategy, {})),
        timezone=tz.key,
        my_name=str(cfg.section("ingest").get("my_name", "Me")),
        reactions=bool(section.get("reactions", True)),
        captions=caption_source(cfg) if section.get("captions", False) else None,
    )


def caption_source(cfg: Config) -> str:
    """Which captions windows use: the configured captioner and caption prompt version,
    plus any `[captions].also` sources ("apple-vision|v1"), joined by "+"."""
    section = cfg.section("captions")
    main = f"{cfg.model('captioner').name}|{section.get('prompt_version', 'v1')}"
    return "+".join([main, *[str(extra) for extra in section.get("also", [])]])


def chunk_all(conn: sqlite3.Connection, cfg: Config) -> tuple[ChunkSettings, Iterator[Chunk]]:
    """Chunk every conversation in app.db with the configured strategy."""
    tz = resolve_timezone(conn, str(cfg.section("chunking").get("timezone", "auto")))
    settings = chunk_settings(cfg, tz)
    strategy = STRATEGIES[settings.strategy]

    def generate() -> Iterator[Chunk]:
        reactions = load_reactions(conn, settings.my_name) if settings.reactions else None
        captions = caption_texts(conn, settings.captions) if settings.captions else None
        for conv in load_conversations(conn):
            messages = load_messages(
                conn, conv, my_name=settings.my_name, reactions=reactions, captions=captions
            )
            yield from strategy(conv, messages, tz, settings.params)

    return settings, generate()
