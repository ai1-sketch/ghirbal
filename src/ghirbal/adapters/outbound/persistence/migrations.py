"""Forward-only, numbered SQLite migrations (R-DATA-1).

The database refuses to open under a build older than its schema, and migrations
are append-only — a released migration is never edited.
"""

from __future__ import annotations

import sqlite3

_MIGRATIONS: tuple[str, ...] = (
    # v1 — the scorecards table (append-only; the full card is a schema-versioned
    # JSON payload, with key columns promoted for querying).
    """
    CREATE TABLE scorecards (
        id               TEXT PRIMARY KEY,
        cv_id            TEXT    NOT NULL,
        created_at       TEXT    NOT NULL,
        schema_version   INTEGER NOT NULL,
        needs_review     INTEGER NOT NULL,
        coverage_percent REAL,
        payload_json     TEXT    NOT NULL
    );
    CREATE INDEX idx_scorecards_cv_id ON scorecards (cv_id);
    """,
)

SCHEMA_VERSION = len(_MIGRATIONS)


def apply_migrations(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS schema_meta (version INTEGER NOT NULL)")
    row = conn.execute("SELECT version FROM schema_meta").fetchone()
    current = int(row[0]) if row else 0
    if current > SCHEMA_VERSION:
        raise RuntimeError(
            f"database schema v{current} is newer than this build "
            f"(v{SCHEMA_VERSION}); refusing to open"
        )
    for index in range(current, SCHEMA_VERSION):
        conn.executescript(_MIGRATIONS[index])
    if row is None:
        conn.execute("INSERT INTO schema_meta (version) VALUES (?)", (SCHEMA_VERSION,))
    else:
        conn.execute("UPDATE schema_meta SET version = ?", (SCHEMA_VERSION,))
    conn.commit()
