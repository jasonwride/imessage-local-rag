"""The per-request database connection shared by every API module."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request


def _db(request: Request) -> Iterator[sqlite3.Connection]:
    """A fresh connection per request.

    FastAPI may open, use and close it on different worker threads (one after the
    other, never at the same time), so the same-thread check is turned off. The
    schema was brought up to date once, in create_app().
    """
    conn = sqlite3.connect(str(request.app.state.cfg.paths.app_db), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


Db = Annotated[sqlite3.Connection, Depends(_db)]
