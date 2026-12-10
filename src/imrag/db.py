"""The application database (data/app.db): connection helper and migrations.

Migrations are plain numbered SQL files in `imrag/migrations/`. The number of
files applied so far is kept in SQLite's `PRAGMA user_version`, so upgrading
is just "run the files after that number, in order".
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def connect(path: Path | str) -> sqlite3.Connection:
    """Open (creating if needed) an application-owned SQLite database."""
    if isinstance(path, Path):
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def connect_readonly(path: Path) -> sqlite3.Connection:
    """Open an existing SQLite file strictly read-only (used for chat.db and AddressBook)."""
    from urllib.parse import quote

    conn = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def migration_files() -> list[Path]:
    return sorted(MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql"))


def migrate(conn: sqlite3.Connection) -> int:
    """Apply any migrations not yet applied. Returns the resulting schema version."""
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for path in migration_files():
        number = int(path.name[:3])
        if number <= current:
            continue
        with conn:  # one transaction per migration file
            conn.executescript("BEGIN;\n" + path.read_text() + f"\nPRAGMA user_version = {number};")
        current = number
    return int(current)


def open_app_db(path: Path) -> sqlite3.Connection:
    """Connect to app.db and bring its schema up to date."""
    conn = connect(path)
    migrate(conn)
    return conn


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
