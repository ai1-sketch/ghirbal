"""Open a SQLite connection with the shared operational policy — ONE place (R-DATA-1/3).

The scorecard repo and the rubric store are siblings that opened the connection identically: the
same ``check_same_thread=False`` (the connection is shared across the web server's worker threads,
serialized by each store's own lock), the same three pragmas, and the same forward-only migrations.
That setup lived twice and could drift; it now lives here (SSOT audit, 2026-07-15).
"""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from ghirbal.adapters.outbound.persistence.migrations import SCHEMA_VERSION, apply_migrations
from ghirbal.domain.errors import GhirbalError

_BUSY_TIMEOUT_MS = 5000  # wait, don't fail, on a brief write lock — suits a single-user local tool
_BACKUP_MARGIN_BYTES = 16 * 1024 * 1024

LOCAL_OWNER = "local"


class MigrationError(GhirbalError):
    """A database upgrade could not start safely (R-DATA-1)."""


def _stored_schema_version(conn: sqlite3.Connection) -> int:
    table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_meta'"
    ).fetchone()
    if table is None:
        return 0
    row = conn.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone()
    return int(row[0]) if row else 0


def _check_integrity(conn: sqlite3.Connection) -> None:
    rows = conn.execute("PRAGMA integrity_check").fetchall()
    if rows == [("ok",)]:
        return
    raise MigrationError(
        "database integrity check failed; refusing to migrate. Restore from a backup, or move "
        "the database file aside to start fresh."
    )


def _check_backup_headroom(db_path: Path) -> None:
    required = db_path.stat().st_size * 2 + _BACKUP_MARGIN_BYTES
    available = shutil.disk_usage(db_path.parent).free
    if available >= required:
        return
    raise MigrationError(
        f"database migration needs {required} bytes free but only {available} are available; "
        "free disk space and retry."
    )


def _backup_database(conn: sqlite3.Connection, db_path: Path) -> None:
    backup_path = db_path.with_name(f"{db_path.name}.pre-v{SCHEMA_VERSION}.bak")
    try:
        # use closing(): a bare ``with sqlite3.connect(...)`` COMMITs but never CLOSES, leaking the
        # backup handle per upgrade (on Windows that can block moving the .bak aside). The online
        # backup API writes destination pages directly, so no commit is needed.
        with closing(sqlite3.connect(backup_path)) as destination:
            conn.backup(destination)
    except sqlite3.Error as exc:
        raise MigrationError(
            f"could not create the pre-migration backup at {backup_path}; refusing to migrate"
        ) from exc


def _preflight_upgrade(conn: sqlite3.Connection, db_path: Path) -> None:
    try:
        if db_path.stat().st_size == 0:
            return
        current = _stored_schema_version(conn)
        if current >= SCHEMA_VERSION:
            return
        _check_integrity(conn)
        _check_backup_headroom(db_path)
        _backup_database(conn, db_path)
    except sqlite3.Error as exc:
        raise MigrationError(
            "database migration preflight failed; refusing to migrate. Restore from a backup, "
            "or move the database file aside to start fresh."
        ) from exc
    except OSError as exc:
        message = "database migration preflight could not inspect local storage"
        raise MigrationError(message) from exc


def open_connection(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
    _preflight_upgrade(conn, db_path)
    conn.execute("PRAGMA journal_mode = WAL")
    apply_migrations(conn)
    return conn
