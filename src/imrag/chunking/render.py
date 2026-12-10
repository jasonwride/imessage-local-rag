"""Turn stored messages into the lines of text that get embedded and searched.

The rendering here is for *retrieval* (compact: a header naming the chat and
date, then "Name: text" lines). Answers are built separately from the
messages themselves, with ids and timestamps, in imrag/retrieval/answer.py.

Anything that changes the rendered text changes what is embedded, so
RENDER_VERSION is part of the index id: bump it when the format changes.
"""

from __future__ import annotations

import os
import sqlite3
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from imrag.db import get_meta, set_meta

RENDER_VERSION = 1

_ATTACHMENT_LABELS = {
    "image": ("photo", "photos"),
    "video": ("video", "videos"),
    "audio": ("audio message", "audio messages"),
    "pdf": ("PDF", "PDFs"),
    "contact": ("contact card", "contact cards"),
    "location": ("location", "locations"),
    "file": ("file", "files"),
}


@dataclass(frozen=True)
class ChunkMessage:
    """A message as the chunker sees it."""

    msg_id: int
    guid: str
    ts: int
    is_from_me: bool
    speaker: str  # short label used on each line
    body: str  # text plus attachment placeholders and reactions


@dataclass(frozen=True)
class Conversation:
    conv_id: int
    kind: str  # direct | group
    title: str
    members: tuple[str, ...]  # display names, without me


def resolve_timezone(conn: sqlite3.Connection, configured: str) -> ZoneInfo:
    """The timezone used for dates in chunk text.

    "auto" means the system timezone *as first seen*, remembered in app.db.
    It must not follow the laptop around: a different timezone would change
    every chunk header and force a complete re-embed.
    """
    name = configured
    if configured == "auto":
        name = get_meta(conn, "display.timezone") or _system_timezone()
        set_meta(conn, "display.timezone", name)
        conn.commit()
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _system_timezone() -> str:
    try:
        target = os.readlink("/etc/localtime")
    except OSError:
        return "UTC"
    marker = "zoneinfo/"
    return target.split(marker, 1)[1] if marker in target else "UTC"


def attachment_text(kinds: str | None, captions: Sequence[str | tuple[str, str]] | None = None) -> str:
    """'image,image,video' -> '[2 photos] [video]'.

    With `captions` (one per captioned photo or video of the message, as plain
    strings for photos or (kind, caption) pairs), those become
    '[photo: <caption>]' / '[video: <caption>]' and any others keep the plain
    placeholder: 'image,image' + ['a red door'] -> '[photo: a red door] [photo]'.
    """
    if not kinds:
        return ""
    counts = Counter(kinds.split(","))
    parts = []
    for entry in captions or []:
        kind, caption = entry if isinstance(entry, tuple) else ("image", entry)
        if counts.get(kind, 0) > 0:
            label = {"video": "video", "audio": "voice message"}.get(kind, "photo")
            parts.append(f"[{label}: {caption}]")
            counts[kind] -= 1
    for kind, (singular, plural) in _ATTACHMENT_LABELS.items():
        n = counts.get(kind, 0)
        if n == 1:
            parts.append(f"[{singular}]")
        elif n > 1:
            parts.append(f"[{n} {plural}]")
    return " ".join(parts)


def short_names(display_names: list[str], resolved: dict[str, bool]) -> dict[str, str]:
    """First names where they are unambiguous within the chat, full names otherwise."""
    firsts = {name: name.split()[0] for name in display_names if resolved.get(name) and name.split()}
    clashes = {first for first, n in Counter(firsts.values()).items() if n > 1}
    return {
        name: firsts[name] if name in firsts and firsts[name] not in clashes else name
        for name in display_names
    }


def header(conv: Conversation, ts: int, tz: ZoneInfo) -> str:
    day = datetime.fromtimestamp(ts, tz).strftime("%A, %B %-d, %Y")
    if conv.kind == "group":
        people = ", ".join(conv.members[:6]) + (", …" if len(conv.members) > 6 else "")
        return f"Group chat: {conv.title} ({people}) — {day}"
    return f"Chat with {conv.title} — {day}"


def load_conversations(conn: sqlite3.Connection) -> list[Conversation]:
    """Conversations that have at least one chunkable message, in a stable order."""
    members: dict[int, list[str]] = {}
    for conv_id, name in conn.execute(
        "SELECT m.conv_id, p.display_name FROM conversation_members m JOIN people p USING (person_id) "
        "ORDER BY p.display_name"
    ):
        members.setdefault(conv_id, []).append(name)
    return [
        Conversation(row[0], row[1], row[2], tuple(members.get(row[0], [])))
        for row in conn.execute(
            "SELECT c.conv_id, c.kind, c.title FROM conversations c WHERE EXISTS "
            "(SELECT 1 FROM messages m WHERE m.conv_id = c.conv_id AND m.kind IN ('text', 'attachment')) "
            "ORDER BY c.conv_id"
        )
    ]


def load_reactions(conn: sqlite3.Connection, my_name: str) -> dict[str, list[tuple[str, str]]]:
    """target message guid -> [(emoji, who)] for the reactions currently showing."""
    out: dict[str, list[tuple[str, str]]] = {}
    for target, emoji, is_from_me, name in conn.execute(
        "SELECT r.target_guid, r.emoji, r.is_from_me, p.display_name FROM current_reactions r "
        "LEFT JOIN handles h ON h.handle_rowid = r.handle_rowid "
        "LEFT JOIN people p ON p.person_id = h.person_id ORDER BY r.ts, r.source_rowid"
    ):
        who = my_name if is_from_me else (name or "someone")
        out.setdefault(target, []).append((emoji or "•", who))
    return out


def caption_texts(
    conn: sqlite3.Connection, source: str, guids: list[str] | None = None
) -> dict[str, list[tuple[str, str]]]:
    """message guid -> (kind, caption) of its photos, videos and voice messages, in attachment order.

    `source` is "<captioner model>|<prompt version>" (ChunkSettings.captions):
    only captions made that way are used, so an index never mixes caption styles.
    Several sources joined by "+" (a vision model plus Apple Vision's reading)
    are combined per attachment with " | ", in that order (a video's sound pass,
    "<model>|sound-v1", adds "Said: ..." when someone speaks). `guids` limits the
    lookup to some messages.
    """
    if guids is not None and not guids:
        return {}
    per_item: dict[str, dict[int, tuple[str, list[str]]]] = {}
    for one in source.split("+"):
        model, _, prompt_version = one.partition("|")
        sql = (
            "SELECT a.msg_guid, a.att_id, a.kind, c.caption FROM attachments a JOIN captions c "
            "ON c.content_hash = a.content_hash AND c.model = ? AND c.prompt_version = ? "
            "WHERE a.kind IN ('image', 'video', 'audio') AND a.is_sticker = 0"
        )
        params: list[str] = [model, prompt_version]
        if guids is not None:
            sql += f" AND a.msg_guid IN ({','.join('?' * len(guids))})"
            params += guids
        for guid, att_id, kind, caption in conn.execute(sql, params):
            if kind == "video" and caption == "(no speech)":
                continue  # the sound pass heard nobody: the frame's description is enough
            per_item.setdefault(guid, {}).setdefault(att_id, (kind, []))[1].append(caption)
    return {
        guid: [(kind, " | ".join(parts)) for _, (kind, parts) in sorted(items.items())]
        for guid, items in per_item.items()
    }


def load_messages(
    conn: sqlite3.Connection,
    conv: Conversation,
    *,
    my_name: str,
    reactions: dict[str, list[tuple[str, str]]] | None = None,
    captions: dict[str, list[tuple[str, str]]] | None = None,
) -> list[ChunkMessage]:
    """The conversation's text and attachment messages, oldest first, ready to chunk."""
    rows = conn.execute(
        "SELECT m.msg_id, m.guid, m.ts, m.is_from_me, m.text, m.attachment_kinds, "
        "p.display_name, p.is_resolved FROM messages m LEFT JOIN people p ON p.person_id = m.sender_id "
        "WHERE m.conv_id = ? AND m.kind IN ('text', 'attachment') ORDER BY m.ts, m.msg_id",
        (conv.conv_id,),
    ).fetchall()
    resolved = {row[6]: bool(row[7]) for row in rows if row[6]}
    labels = short_names(sorted(resolved), resolved)

    out = []
    for msg_id, guid, ts, is_from_me, text, kinds, name, _ in rows:
        photo_captions = captions.get(guid) if captions else None
        body = " ".join(part for part in ((text or "").strip(), attachment_text(kinds, photo_captions)) if part)
        if reactions and guid in reactions:
            first_names = labels | {my_name: my_name}
            body += " (" + ", ".join(f"{emoji} {first_names.get(who, who)}" for emoji, who in reactions[guid]) + ")"
        if not body:
            continue
        speaker = my_name if is_from_me else labels.get(name, name or "Unknown")
        out.append(ChunkMessage(msg_id, guid, ts, bool(is_from_me), speaker, body))
    return out
