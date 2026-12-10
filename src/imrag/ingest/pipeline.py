"""Incremental, re-runnable ingestion: chat.db snapshot -> data/app.db.

One run does, in order:

1. snapshot chat.db (read-only source, private copy)
2. refresh people + handles from Contacts          (always full; small)
3. refresh conversations from chat rows            (always full; small)
4. upsert message rows newer than the watermark, plus a look-back window and
   any older row edited/unsent since the last run   (the incremental part)
5. re-derive each message's conversation and sender from the fresh mappings
6. drop "Recently Deleted" messages, refresh group membership and titles

Every step is idempotent: running it twice changes nothing, and `full=True`
re-reads everything through the same upserts. Stats are aggregates only.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from imrag.config import Config
from imrag.db import connect_readonly, get_meta, open_app_db, set_meta
from imrag.ingest import attachments as attachment_files
from imrag.ingest.apple_time import apple_to_unix
from imrag.ingest.contacts import ContactBook, load_contacts, normalize_handle
from imrag.ingest.parse import (
    attachment_kind,
    classify_kind,
    extract_text,
    parse_edit_info,
    parse_tapback,
    system_event,
)
from imrag.ingest.snapshot import snapshot_chat_db
from imrag.log import get_logger

log = get_logger(__name__)

BATCH_ROWS = 2000
GROUP_CHAT_STYLE = 43  # chat.style: 43 = group, 45 = one-to-one

# Columns that only exist on newer macOS versions; older databases get NULL.
_OPTIONAL_MESSAGE_COLUMNS = (
    "date_edited", "date_retracted", "message_summary_info", "thread_originator_guid",
    "associated_message_emoji", "balloon_bundle_id", "is_audio_message", "group_action_type",
)


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _has_table(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return row is not None


# ---------------------------------------------------------------------------
# People and handles
# ---------------------------------------------------------------------------
def _upsert_person(app: sqlite3.Connection, key: str, name: str, resolved: bool) -> int:
    app.execute(
        "INSERT INTO people(person_key, display_name, is_resolved) VALUES (?, ?, ?) "
        "ON CONFLICT(person_key) DO UPDATE SET display_name = excluded.display_name, "
        "is_resolved = excluded.is_resolved",
        (key, name, int(resolved)),
    )
    return int(app.execute("SELECT person_id FROM people WHERE person_key = ?", (key,)).fetchone()[0])


def _person_for_identifier(app: sqlite3.Connection, book: ContactBook, identifier: str) -> int:
    """Find or create the person behind a phone number / email."""
    normalized = normalize_handle(identifier)
    name = book.names.get(normalized)
    if name:
        return _upsert_person(app, f"name:{name.casefold()}", name, True)
    return _upsert_person(app, f"handle:{normalized}", identifier, False)


def sync_people(src: sqlite3.Connection, app: sqlite3.Connection, book: ContactBook) -> None:
    app.execute("DELETE FROM handles")
    for rowid, identifier, service in src.execute("SELECT ROWID, id, service FROM handle"):
        if not identifier:
            continue
        person_id = _person_for_identifier(app, book, identifier)
        app.execute(
            "INSERT INTO handles(handle_rowid, identifier, normalized, service, person_id) "
            "VALUES (?, ?, ?, ?, ?)",
            (rowid, identifier, normalize_handle(identifier), service, person_id),
        )


# ---------------------------------------------------------------------------
# Conversations
# ---------------------------------------------------------------------------
def sync_conversations(src: sqlite3.Connection, app: sqlite3.Connection, book: ContactBook) -> None:
    """Map every chat.db chat row onto a merged conversation.

    Direct chats merge per person (so the SMS and iMessage threads with one
    contact become one conversation); group chats merge per chat_identifier
    (the room id, which is the same across service variants of one group).
    """
    handle_person = {
        row[0]: row[1] for row in app.execute("SELECT handle_rowid, person_id FROM handles")
    }
    person_key = {row[0]: row[1] for row in app.execute("SELECT person_id, person_key FROM people")}
    person_name = {row[0]: row[1] for row in app.execute("SELECT person_id, display_name FROM people")}

    members: dict[int, set[int]] = {}
    for chat_id, handle_id in src.execute("SELECT chat_id, handle_id FROM chat_handle_join"):
        if handle_id in handle_person:
            members.setdefault(chat_id, set()).add(handle_person[handle_id])

    chat_columns = _columns(src, "chat")
    service_col = "service_name" if "service_name" in chat_columns else "NULL"
    chats = src.execute(
        f"SELECT ROWID, guid, chat_identifier, display_name, style, {service_col} FROM chat"
    ).fetchall()

    app.execute("DELETE FROM chat_map")
    app.execute("DELETE FROM conversation_members")
    for chat_rowid, guid, identifier, display_name, style, service in chats:
        identifier = identifier or guid or f"chat-{chat_rowid}"
        chat_members = members.get(chat_rowid, set())
        is_group = style == GROUP_CHAT_STYLE or (
            style not in (GROUP_CHAT_STYLE, 45)
            and (len(chat_members) > 1 or identifier.startswith("chat"))
        )
        if is_group:
            conv_key, kind, person_id = f"group:{identifier}", "group", None
            title = (display_name or "").strip()
        else:
            if len(chat_members) == 1:
                person_id = next(iter(chat_members))
            else:
                person_id = _person_for_identifier(app, book, identifier)
                person_key[person_id] = app.execute(
                    "SELECT person_key FROM people WHERE person_id = ?", (person_id,)
                ).fetchone()[0]
                person_name[person_id] = app.execute(
                    "SELECT display_name FROM people WHERE person_id = ?", (person_id,)
                ).fetchone()[0]
            conv_key, kind = f"direct:{person_key[person_id]}", "direct"
            title = person_name[person_id]
            chat_members = {person_id}

        # A named variant of a group wins over an unnamed duplicate chat row.
        app.execute(
            "INSERT INTO conversations(conv_key, kind, title, person_id) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(conv_key) DO UPDATE SET kind = excluded.kind, person_id = excluded.person_id, "
            "title = CASE WHEN excluded.title != '' THEN excluded.title ELSE conversations.title END",
            (conv_key, kind, title, person_id),
        )
        conv_id = app.execute(
            "SELECT conv_id FROM conversations WHERE conv_key = ?", (conv_key,)
        ).fetchone()[0]
        app.execute(
            "INSERT INTO chat_map(chat_rowid, conv_id, chat_guid, service) VALUES (?, ?, ?, ?)",
            (chat_rowid, conv_id, guid, service),
        )
        app.executemany(
            "INSERT OR IGNORE INTO conversation_members(conv_id, person_id) VALUES (?, ?)",
            [(conv_id, pid) for pid in chat_members],
        )


def _finish_conversations(app: sqlite3.Connection) -> None:
    """After messages are in: add senders as members, title unnamed groups, drop stale rows."""
    app.execute(
        "INSERT OR IGNORE INTO conversation_members(conv_id, person_id) "
        "SELECT DISTINCT conv_id, sender_id FROM messages "
        "WHERE conv_id IS NOT NULL AND sender_id IS NOT NULL"
    )
    # Conversations left over from an earlier identity (e.g. a number that has
    # since been given a contact name) are no longer referenced by any chat.
    app.execute("DELETE FROM conversations WHERE conv_id NOT IN (SELECT conv_id FROM chat_map)")
    app.execute(
        "DELETE FROM people WHERE person_id NOT IN (SELECT person_id FROM handles) "
        "AND person_id NOT IN (SELECT person_id FROM conversations WHERE person_id IS NOT NULL) "
        "AND person_id NOT IN (SELECT person_id FROM conversation_members)"
    )
    unnamed = app.execute(
        "SELECT conv_id FROM conversations WHERE kind = 'group' AND title = ''"
    ).fetchall()
    for (conv_id,) in unnamed:
        names = [
            row[0]
            for row in app.execute(
                "SELECT p.display_name FROM conversation_members m JOIN people p USING (person_id) "
                "WHERE m.conv_id = ? ORDER BY p.display_name",
                (conv_id,),
            )
        ]
        title = ", ".join(names[:4]) + (f" +{len(names) - 4}" if len(names) > 4 else "")
        app.execute(
            "UPDATE conversations SET title = ? WHERE conv_id = ?",
            (f"Group: {title}" if title else "Group chat", conv_id),
        )


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------
def _message_select(src: sqlite3.Connection) -> str:
    """SELECT for message rows; columns missing on older macOS become NULL."""
    present = _columns(src, "message")
    optional = ", ".join(
        f"m.{col}" if col in present else f"NULL AS {col}" for col in _OPTIONAL_MESSAGE_COLUMNS
    )
    return (
        "SELECT m.ROWID AS rowid, m.guid, m.text, m.attributedBody, m.handle_id, m.service, "
        "m.date, m.is_from_me, m.item_type, m.associated_message_guid, m.associated_message_type, "
        f"{optional}, "
        "(SELECT MIN(j.chat_id) FROM chat_message_join j WHERE j.message_id = m.ROWID) AS chat_rowid, "
        "(SELECT COUNT(*) FROM chat_message_join j WHERE j.message_id = m.ROWID) AS n_chats "
        "FROM message m "
    )


def _iter_new_rows(src: sqlite3.Connection, after_rowid: int) -> Iterator[list[sqlite3.Row]]:
    """Yield batches of message rows with ROWID > after_rowid, in ROWID order."""
    select = _message_select(src)
    while True:
        batch = src.execute(
            select + "WHERE m.ROWID > ? ORDER BY m.ROWID LIMIT ?", (after_rowid, BATCH_ROWS)
        ).fetchall()
        if not batch:
            return
        yield batch
        after_rowid = batch[-1]["rowid"]


def _iter_edited_rows(
    src: sqlite3.Connection, up_to_rowid: int, edit_marker: int
) -> Iterator[list[sqlite3.Row]]:
    """Yield older rows that were edited or unsent since the last run."""
    present = _columns(src, "message")
    conditions = [f"m.{col} > :marker" for col in ("date_edited", "date_retracted") if col in present]
    if not conditions:
        return
    rows = src.execute(
        _message_select(src) + f"WHERE m.ROWID <= :rowid AND ({' OR '.join(conditions)}) ORDER BY m.ROWID",
        {"rowid": up_to_rowid, "marker": edit_marker},
    ).fetchall()
    for start in range(0, len(rows), BATCH_ROWS):
        yield rows[start : start + BATCH_ROWS]


def _attachments_for(src: sqlite3.Connection, rowids: list[int]) -> dict[int, list[sqlite3.Row]]:
    if not rowids:
        return {}
    present = _columns(src, "attachment")
    hide = "a.hide_attachment" if "hide_attachment" in present else "0"
    sticker = "a.is_sticker" if "is_sticker" in present else "0"
    placeholders = ",".join("?" * len(rowids))
    out: dict[int, list[sqlite3.Row]] = {}
    for row in src.execute(
        f"SELECT j.message_id, a.ROWID AS att_id, a.mime_type, a.uti, a.transfer_name, "
        f"a.total_bytes, {sticker} AS is_sticker, {hide} AS hidden "
        f"FROM message_attachment_join j JOIN attachment a ON a.ROWID = j.attachment_id "
        f"WHERE j.message_id IN ({placeholders}) ORDER BY j.message_id, a.ROWID",
        rowids,
    ):
        out.setdefault(row["message_id"], []).append(row)
    return out


def _is_visible_attachment(att: sqlite3.Row) -> bool:
    """Link-preview payloads are stored as attachments but are not user content."""
    name = att["transfer_name"] or ""
    return not att["hidden"] and not name.endswith(".pluginPayloadAttachment")


_UPSERT_MESSAGE = """
INSERT INTO messages (guid, source_rowid, chat_rowid, handle_rowid, is_from_me, ts, kind, text,
                      text_source, service, reply_to_guid, is_edited, edit_history, n_attachments,
                      attachment_kinds, system_event, app_bundle)
VALUES (:guid, :source_rowid, :chat_rowid, :handle_rowid, :is_from_me, :ts, :kind, :text,
        :text_source, :service, :reply_to_guid, :is_edited, :edit_history, :n_attachments,
        :attachment_kinds, :system_event, :app_bundle)
ON CONFLICT(guid) DO UPDATE SET
    source_rowid = excluded.source_rowid, chat_rowid = excluded.chat_rowid,
    handle_rowid = excluded.handle_rowid, is_from_me = excluded.is_from_me, ts = excluded.ts,
    kind = excluded.kind, text = excluded.text, text_source = excluded.text_source,
    service = excluded.service, reply_to_guid = excluded.reply_to_guid,
    is_edited = excluded.is_edited, edit_history = excluded.edit_history,
    n_attachments = excluded.n_attachments, attachment_kinds = excluded.attachment_kinds,
    system_event = excluded.system_event, app_bundle = excluded.app_bundle
"""

_UPSERT_REACTION = """
INSERT INTO reactions (guid, source_rowid, target_guid, target_part, is_from_me, handle_rowid,
                       kind, emoji, is_removal, ts)
VALUES (:guid, :source_rowid, :target_guid, :target_part, :is_from_me, :handle_rowid,
        :kind, :emoji, :is_removal, :ts)
ON CONFLICT(guid) DO UPDATE SET
    source_rowid = excluded.source_rowid, target_guid = excluded.target_guid,
    target_part = excluded.target_part, is_from_me = excluded.is_from_me,
    handle_rowid = excluded.handle_rowid, kind = excluded.kind, emoji = excluded.emoji,
    is_removal = excluded.is_removal, ts = excluded.ts
"""


def _existing(app: sqlite3.Connection, table: str, guids: list[str]) -> set[str]:
    placeholders = ",".join("?" * len(guids))
    return {
        row[0] for row in app.execute(f"SELECT guid FROM {table} WHERE guid IN ({placeholders})", guids)
    }


def _ingest_batch(
    src: sqlite3.Connection,
    app: sqlite3.Connection,
    rows: list[sqlite3.Row],
    skip_rowids: set[int],
    stats: Counter[str],
) -> int:
    """Upsert one batch. Returns the largest edit/unsend marker seen in it."""
    attachments = _attachments_for(src, [row["rowid"] for row in rows])
    guids = [row["guid"] for row in rows]
    known_messages = _existing(app, "messages", guids)
    known_reactions = _existing(app, "reactions", guids)
    max_marker = 0

    for row in rows:
        stats["rows_read"] += 1
        max_marker = max(max_marker, row["date_edited"] or 0, row["date_retracted"] or 0)
        if row["rowid"] in skip_rowids:
            stats["skipped_recently_deleted"] += 1
            continue
        ts = apple_to_unix(row["date"])
        if ts is None:
            stats["skipped_no_date"] += 1
            continue

        tapback = parse_tapback(
            row["associated_message_type"], row["associated_message_guid"],
            row["associated_message_emoji"],
        )
        if tapback is not None:
            app.execute(
                _UPSERT_REACTION,
                {
                    "guid": row["guid"], "source_rowid": row["rowid"],
                    "target_guid": tapback.target_guid, "target_part": tapback.target_part,
                    "is_from_me": int(bool(row["is_from_me"])), "handle_rowid": row["handle_id"] or None,
                    "kind": tapback.kind, "emoji": tapback.emoji,
                    "is_removal": int(tapback.is_removal), "ts": ts,
                },
            )
            stats["tapbacks_updated" if row["guid"] in known_reactions else "tapbacks_inserted"] += 1
            continue

        if row["chat_rowid"] is None:
            stats["skipped_no_chat"] += 1
            continue
        if row["n_chats"] > 1:
            stats["in_multiple_chats"] += 1

        text, text_source = extract_text(row["text"], row["attributedBody"])
        edit = parse_edit_info(
            row["message_summary_info"], row["date_edited"], row["date_retracted"], text
        )
        visible = [att for att in attachments.get(row["rowid"], []) if _is_visible_attachment(att)]
        kinds = [attachment_kind(att["mime_type"], att["uti"]) for att in visible]
        kind = classify_kind(
            text=text,
            n_visible_attachments=len(visible),
            item_type=row["item_type"],
            associated_type=row["associated_message_type"],
            is_unsent=edit.is_unsent,
            is_audio_message=bool(row["is_audio_message"]),
            balloon_bundle_id=row["balloon_bundle_id"],
        )
        app.execute(
            _UPSERT_MESSAGE,
            {
                "guid": row["guid"], "source_rowid": row["rowid"], "chat_rowid": row["chat_rowid"],
                "handle_rowid": row["handle_id"] or None,
                "is_from_me": int(bool(row["is_from_me"])), "ts": ts, "kind": kind,
                "text": text or None, "text_source": text_source, "service": row["service"],
                "reply_to_guid": row["thread_originator_guid"],
                "is_edited": int(edit.is_edited),
                "edit_history": json.dumps(edit.history) if edit.history else None,
                "n_attachments": len(visible),
                "attachment_kinds": ",".join(kinds) or None,
                "system_event": system_event(row["item_type"], row["group_action_type"])
                if kind == "system" else None,
                "app_bundle": row["balloon_bundle_id"],
            },
        )
        # Upsert rather than delete-and-insert, so file details and a content hash survive a re-read.
        keep = [att["att_id"] for att in visible]
        app.execute(
            f"DELETE FROM attachments WHERE msg_guid = ? AND att_id NOT IN ({','.join('?' * len(keep))})",
            [row["guid"], *keep],
        )
        app.executemany(
            "INSERT INTO attachments(att_id, msg_guid, kind, mime_type, uti, transfer_name, total_bytes, "
            "is_sticker) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(att_id) DO UPDATE SET "
            "msg_guid = excluded.msg_guid, kind = excluded.kind, mime_type = excluded.mime_type, "
            "uti = excluded.uti, transfer_name = excluded.transfer_name, "
            "total_bytes = excluded.total_bytes, is_sticker = excluded.is_sticker",
            [
                (att["att_id"], row["guid"], att_kind, att["mime_type"], att["uti"],
                 att["transfer_name"], att["total_bytes"], int(bool(att["is_sticker"])))
                for att, att_kind in zip(visible, kinds, strict=True)
            ],
        )
        stats["messages_updated" if row["guid"] in known_messages else "messages_inserted"] += 1
    return max_marker


def _remap_messages(app: sqlite3.Connection) -> None:
    """Point every message at its current conversation and sender.

    Done in SQL for all rows so that a contact added (or renamed) after a
    message was first ingested still re-attributes the old messages.
    """
    app.execute(
        "UPDATE messages SET conv_id = (SELECT c.conv_id FROM chat_map c WHERE c.chat_rowid = messages.chat_rowid) "
        "WHERE conv_id IS NOT (SELECT c.conv_id FROM chat_map c WHERE c.chat_rowid = messages.chat_rowid)"
    )
    # Sender: the handle's person; for a received message in a direct chat
    # with no handle recorded, fall back to the conversation's person.
    sender = (
        "CASE WHEN messages.is_from_me = 1 THEN NULL ELSE COALESCE("
        "(SELECT h.person_id FROM handles h WHERE h.handle_rowid = messages.handle_rowid), "
        "(SELECT c.person_id FROM conversations c WHERE c.conv_id = messages.conv_id)) END"
    )
    app.execute(f"UPDATE messages SET sender_id = {sender} WHERE sender_id IS NOT {sender}")


def _recently_deleted_rowids(src: sqlite3.Connection) -> set[int]:
    if not _has_table(src, "chat_recoverable_message_join"):
        return set()
    return {row[0] for row in src.execute("SELECT message_id FROM chat_recoverable_message_join")}


def _delete_messages(app: sqlite3.Connection, source_rowids: Iterable[int]) -> int:
    deleted = 0
    for rowid in source_rowids:
        row = app.execute("SELECT guid FROM messages WHERE source_rowid = ?", (rowid,)).fetchone()
        if row is None:
            continue
        app.execute("DELETE FROM attachments WHERE msg_guid = ?", (row[0],))
        app.execute("DELETE FROM messages WHERE guid = ?", (row[0],))
        deleted += 1
    return deleted


# ---------------------------------------------------------------------------
# Summary statistics (aggregates only)
# ---------------------------------------------------------------------------
def summarize(app: sqlite3.Connection) -> dict[str, Any]:
    """Aggregate description of what is in app.db. Contains no message content."""

    def scalar(sql: str) -> Any:
        return app.execute(sql).fetchone()[0]

    def grouped(sql: str) -> dict[str, int]:
        return {str(key): int(count) for key, count in app.execute(sql)}

    n_messages = scalar("SELECT COUNT(*) FROM messages")
    received = scalar("SELECT COUNT(*) FROM messages WHERE is_from_me = 0 AND kind != 'system'")
    received_resolved = scalar(
        "SELECT COUNT(*) FROM messages m JOIN people p ON p.person_id = m.sender_id "
        "WHERE m.is_from_me = 0 AND m.kind != 'system' AND p.is_resolved = 1"
    )
    first_ts, last_ts = app.execute("SELECT MIN(ts), MAX(ts) FROM messages").fetchone()
    return {
        "messages": n_messages,
        "by_kind": grouped("SELECT kind, COUNT(*) FROM messages GROUP BY kind"),
        "by_text_source": grouped("SELECT text_source, COUNT(*) FROM messages GROUP BY text_source"),
        "by_service": grouped("SELECT COALESCE(service, 'unknown'), COUNT(*) FROM messages GROUP BY 1"),
        "from_me": scalar("SELECT COUNT(*) FROM messages WHERE is_from_me = 1"),
        "edited": scalar("SELECT COUNT(*) FROM messages WHERE is_edited = 1"),
        "edited_with_history": scalar("SELECT COUNT(*) FROM messages WHERE edit_history IS NOT NULL"),
        "unsent": scalar("SELECT COUNT(*) FROM messages WHERE kind = 'unsent'"),
        "inline_replies": scalar("SELECT COUNT(*) FROM messages WHERE reply_to_guid IS NOT NULL"),
        "no_conversation": scalar("SELECT COUNT(*) FROM messages WHERE conv_id IS NULL"),
        "attachments_by_kind": grouped("SELECT kind, COUNT(*) FROM attachments GROUP BY kind"),
        "attachment_files": attachment_files.availability(app),
        "reaction_events": scalar("SELECT COUNT(*) FROM reactions"),
        "reactions_by_kind": grouped("SELECT kind, COUNT(*) FROM reactions WHERE is_removal = 0 GROUP BY kind"),
        "reaction_removals": scalar("SELECT COUNT(*) FROM reactions WHERE is_removal = 1"),
        "reactions_current": scalar("SELECT COUNT(*) FROM current_reactions"),
        "reactions_orphan_target": scalar(
            "SELECT COUNT(*) FROM reactions r WHERE NOT EXISTS "
            "(SELECT 1 FROM messages m WHERE m.guid = r.target_guid)"
        ),
        "conversations": grouped(
            "SELECT kind, COUNT(*) FROM conversations c WHERE EXISTS "
            "(SELECT 1 FROM messages m WHERE m.conv_id = c.conv_id) GROUP BY kind"
        ),
        "conversations_merged_from_multiple_chats": scalar(
            "SELECT COUNT(*) FROM (SELECT conv_id FROM chat_map GROUP BY conv_id HAVING COUNT(*) > 1)"
        ),
        "people": scalar("SELECT COUNT(*) FROM people"),
        "people_resolved": scalar("SELECT COUNT(*) FROM people WHERE is_resolved = 1"),
        "handles": scalar("SELECT COUNT(*) FROM handles"),
        "received_messages_with_resolved_sender_pct": round(100 * received_resolved / received, 1)
        if received else None,
        "first_message_utc": time.strftime("%Y-%m-%d", time.gmtime(first_ts)) if first_ts else None,
        "last_message_utc": time.strftime("%Y-%m-%d", time.gmtime(last_ts)) if last_ts else None,
    }


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def run_ingest(
    cfg: Config,
    *,
    full: bool = False,
    prune_missing: bool = False,
    source_db: Path | None = None,
    addressbook_dir: Path | None = None,
) -> dict[str, Any]:
    """Run one ingestion pass and return its stats (also stored in `ingest_runs`).

    `source_db` / `addressbook_dir` default to the configured real locations;
    tests and the synthetic fixture pass their own.
    """
    started = time.time()
    ingest_cfg = cfg.section("ingest")
    lookback = int(ingest_cfg.get("lookback_rows", 5000))

    snapshot = snapshot_chat_db(source_db or cfg.paths.chat_db, cfg.paths.snapshot_dir / "chat.db")
    book = load_contacts(addressbook_dir or cfg.paths.addressbook_dir, cfg.paths.contacts_override)

    src = connect_readonly(snapshot.path)
    app = open_app_db(cfg.paths.app_db)
    stats: Counter[str] = Counter()
    try:
        run_id = app.execute(
            "INSERT INTO ingest_runs(started_at, mode) VALUES (?, ?)",
            (int(started), "full" if full else "incremental"),
        ).lastrowid
        app.commit()

        watermark = 0 if full else int(get_meta(app, "ingest.max_rowid", "0") or 0)
        edit_marker = 0 if full else int(get_meta(app, "ingest.edit_marker", "0") or 0)
        skip = _recently_deleted_rowids(src) if ingest_cfg.get("skip_recently_deleted", True) else set()

        with app:  # one transaction: a failed run leaves the previous state intact
            sync_people(src, app, book)
            sync_conversations(src, app, book)

            new_marker = edit_marker
            start_after = max(0, watermark - lookback)
            for batch in _iter_new_rows(src, start_after):
                new_marker = max(new_marker, _ingest_batch(src, app, batch, skip, stats))
            if start_after > 0:
                for batch in _iter_edited_rows(src, start_after, edit_marker):
                    stats["edited_rows_reread"] += len(batch)
                    new_marker = max(new_marker, _ingest_batch(src, app, batch, skip, stats))

            stats["removed_recently_deleted"] = _delete_messages(app, skip)
            if prune_missing:
                source_rowids = {row[0] for row in src.execute("SELECT ROWID FROM message")}
                ours = [row[0] for row in app.execute("SELECT source_rowid FROM messages")]
                stats["pruned_missing"] = _delete_messages(
                    app, (rowid for rowid in ours if rowid not in source_rowids)
                )

            _remap_messages(app)
            _finish_conversations(app)
            files = attachment_files.refresh_files(src, app, cfg.paths.attachments_home)
            stats.update({f"attachment_files_{key}": value for key, value in files.items()})

            max_rowid = src.execute("SELECT COALESCE(MAX(ROWID), 0) FROM message").fetchone()[0]
            set_meta(app, "ingest.max_rowid", str(max_rowid))
            set_meta(app, "ingest.edit_marker", str(new_marker))

        result: dict[str, Any] = {
            "mode": "full" if full else "incremental",
            "seconds": round(time.time() - started, 2),
            "snapshot_mb": round(snapshot.size_bytes / 1e6, 1),
            "snapshot_seconds": round(snapshot.seconds, 2),
            "contacts": {
                "sources": book.n_sources, "records": book.n_records, "handles": len(book.names),
                "conflicts": book.n_conflicts, "overrides": book.n_overrides, "errors": book.errors,
            },
            "run": dict(sorted(stats.items())),
            "totals": summarize(app),
        }
        app.execute(
            "UPDATE ingest_runs SET finished_at = ?, stats = ? WHERE run_id = ?",
            (int(time.time()), json.dumps(result), run_id),
        )
        app.commit()
        log.info("ingest %s: %s", result["mode"], result["run"])
        return result
    finally:
        src.close()
        app.close()
