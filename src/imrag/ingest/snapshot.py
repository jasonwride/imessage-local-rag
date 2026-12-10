"""Take a consistent, private copy of chat.db without ever writing to it.

chat.db is opened with SQLite's `mode=ro` and copied with the online backup
API, which reads through the write-ahead log, so the copy is consistent even
while Messages.app is running. All later reads use the copy.
"""

from __future__ import annotations

import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from imrag.db import connect_readonly

FULL_DISK_ACCESS_HELP = (
    "Cannot read {path}.\n"
    "macOS protects the Messages database. Grant Full Disk Access to the app that runs this\n"
    "command (Terminal, iTerm, or the Claude desktop app): System Settings > Privacy & Security\n"
    "> Full Disk Access, then restart that app and re-run."
)


class ChatDbAccessError(Exception):
    """chat.db exists but cannot be opened — almost always missing Full Disk Access."""


@dataclass(frozen=True)
class SnapshotInfo:
    path: Path
    size_bytes: int
    seconds: float


def snapshot_chat_db(source: Path, dest: Path) -> SnapshotInfo:
    """Copy `source` (read-only) to `dest`, replacing any previous snapshot atomically."""
    if not source.exists():
        raise FileNotFoundError(f"chat.db not found at {source}")

    started = time.monotonic()
    try:
        src = connect_readonly(source)
        src.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlite3.Error as exc:
        raise ChatDbAccessError(FULL_DISK_ACCESS_HELP.format(path=source)) from exc

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.unlink(missing_ok=True)
    dst = sqlite3.connect(str(tmp))
    try:
        src.backup(dst)
        # The copy inherits WAL mode; switch it to a single plain file.
        dst.execute("PRAGMA journal_mode = DELETE")
        dst.commit()
    finally:
        dst.close()
        src.close()
    os.replace(tmp, dest)
    return SnapshotInfo(path=dest, size_bytes=dest.stat().st_size, seconds=time.monotonic() - started)
