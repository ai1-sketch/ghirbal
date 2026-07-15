"""Open a SQLite connection with the shared operational policy — ONE place (R-DATA-1/3).

The scorecard repo and the rubric store are siblings that opened the connection identically: the
same ``check_same_thread=False`` (the connection is shared across the web server's worker threads,
serialized by each store's own lock), the same three pragmas, and the same forward-only migrations.
That setup lived twice and could drift; it now lives here (SSOT audit, 2026-07-15).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ghirbal.adapters.outbound.persistence.migrations import apply_migrations

_BUSY_TIMEOUT_MS = 5000  # wait, don't fail, on a brief write lock — suits a single-user local tool


def open_connection(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA journal_mode = WAL")
    apply_migrations(conn)
    return conn
