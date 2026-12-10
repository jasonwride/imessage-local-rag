"""Attachment files: where each one is, whether it is on this Mac, and its content hash.

chat.db stores an attachment's path as `~/Library/Messages/Attachments/...`.
With Messages in iCloud, a row can exist while its file does not (the photo
stays in the cloud until someone opens it), and a missing file can appear
later. So availability is re-checked on every ingest for every attachment;
that is one `stat` per file, well under a second for tens of thousands.

Files are only read, never written. The content hash is computed lazily by
whoever first needs it (the caption queue), then kept until the size changes.
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from typing import Any

HASH_CHUNK = 1 << 20


def resolve_path(filename: str | None, home: Path) -> Path | None:
    """chat.db's stored path -> a path on this machine (None if there is no usable path)."""
    if not filename:
        return None
    if filename == "~" or filename.startswith("~/"):
        return home / filename[2:]
    path = Path(filename)
    return path if path.is_absolute() else None


def file_hash(path: Path) -> str:
    """sha256 of a file's bytes, read in 1 MB pieces."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(HASH_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def refresh_files(src: sqlite3.Connection, app: sqlite3.Connection, home: Path) -> dict[str, int]:
    """Copy each attachment's path and transfer state from chat.db and check the file is there.

    Only rows already in app.db (visible attachments of ingested messages)
    are touched. A content hash is dropped when the file's size changed.
    Returns aggregate counts.
    """
    present = _columns(src, "attachment")
    filename = "filename" if "filename" in present else "NULL"
    transfer = "transfer_state" if "transfer_state" in present else "NULL"
    source = {
        row[0]: (row[1], row[2])
        for row in src.execute(f"SELECT ROWID, {filename}, {transfer} FROM attachment")
    }
    stats = {"checked": 0, "on_disk": 0, "missing": 0, "no_path": 0, "hash_cleared": 0}
    updates: list[tuple[Any, ...]] = []
    for att_id, hashed_bytes in app.execute("SELECT att_id, hashed_bytes FROM attachments").fetchall():
        stored, state = source.get(att_id, (None, None))
        path = resolve_path(stored, home)
        size: int | None = None
        if path is None:
            stats["no_path"] += 1
        else:
            try:
                size = path.stat().st_size if path.is_file() else None
            except OSError:
                size = None
            stats["on_disk" if size is not None else "missing"] += 1
        stats["checked"] += 1
        # A file that went back to iCloud keeps its hash (and so its caption); a changed file does not.
        clear_hash = hashed_bytes is not None and size is not None and size != hashed_bytes
        stats["hash_cleared"] += clear_hash
        on_disk = None if path is None else int(size is not None)
        updates.append((stored, state, on_disk, size, int(clear_hash), int(clear_hash), att_id))
    app.executemany(
        "UPDATE attachments SET filename = ?, transfer_state = ?, on_disk = ?, file_bytes = ?, "
        "content_hash = CASE WHEN ? THEN NULL ELSE content_hash END, "
        "hashed_bytes = CASE WHEN ? THEN NULL ELSE hashed_bytes END "
        "WHERE att_id = ?",
        updates,
    )
    return stats


def availability(app: sqlite3.Connection) -> dict[str, Any]:
    """Attachment counts by kind and availability (stickers left out). Aggregates only.

    on_disk: the file is on this Mac. missing: chat.db has a path but no file
    (usually iCloud-only). no_path: chat.db has no path at all.
    """
    by_kind: dict[str, dict[str, int]] = {}
    for kind, on_disk, n, size in app.execute(
        "SELECT kind, on_disk, COUNT(*), COALESCE(SUM(file_bytes), 0) FROM attachments "
        "WHERE is_sticker = 0 GROUP BY kind, on_disk ORDER BY kind"
    ):
        entry = by_kind.setdefault(str(kind), {"total": 0, "on_disk": 0, "missing": 0, "no_path": 0})
        entry["total"] += n
        label = {1: "on_disk", 0: "missing"}.get(on_disk, "no_path")
        entry[label] += n
        if on_disk == 1:
            entry["on_disk_mb"] = round(size / 1e6)
    hashed = app.execute("SELECT COUNT(*) FROM attachments WHERE content_hash IS NOT NULL").fetchone()[0]
    return {"by_kind": by_kind, "hashed": int(hashed)}
