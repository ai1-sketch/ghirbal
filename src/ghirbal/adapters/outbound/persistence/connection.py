"""Open a SQLite connection with the shared operational policy — ONE place (R-DATA-1/3).

The scorecard repo and the rubric store are siblings that opened the connection identically: the
same ``check_same_thread=False`` (the connection is shared across the web server's worker threads,
serialized by each store's own lock), the same three pragmas, and the same forward-only migrations.
That setup lived twice and could drift; it now lives here (SSOT audit, 2026-07-15).
"""

from __future__ import annotations

import shutil
import sqlite3
import time
from contextlib import closing, suppress
from pathlib import Path

from ghirbal.adapters.outbound.persistence.migrations import SCHEMA_VERSION, apply_migrations
from ghirbal.domain.errors import GhirbalError

_BUSY_TIMEOUT_MS = 5000  # wait, don't fail, on a brief write lock — suits a single-user local tool
# The delete->WAL CONVERSION takes an exclusive pager lock that BYPASSES busy_timeout (measured:
# it fails in ~0.4 ms while a normal write on the same connection waits out the full timeout), so
# the WAL switch gets its own bounded manual retry with the SAME budget (red-team, two-process).
_WAL_RETRY_BUDGET_MS = _BUSY_TIMEOUT_MS
_WAL_RETRY_PAUSE_S = 0.05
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


def _switch_to_wal(conn: sqlite3.Connection) -> None:
    """Enter WAL mode, riding out a racing first-open's exclusive conversion lock (R-DATA-1).

    On a simultaneous first open of a delete-mode DB the losing process's conversion gets
    SQLITE_BUSY in under a millisecond — the pager's exclusive-lock poll bypasses the busy
    handler — and used to crash the loser with a raw "database is locked" (measured 3/12 runs,
    red-team). Retry within the same budget the busy handler gets; a winner's finished conversion
    makes the next attempt an instant no-op. Still locked after the budget -> a typed refusal.
    """
    deadline = time.monotonic() + _WAL_RETRY_BUDGET_MS / 1000
    while True:
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as exc:
            # Classify by the sqlite error CODE (SQLITE_BUSY/LOCKED) — the robust axis; message
            # wording can vary by sqlite build/locale. The message check stays as a fallback for
            # exceptions with no code attached (a hand-raised OperationalError in tests). Anything
            # that is neither is a real failure — surface it untouched.
            errorcode = getattr(exc, "sqlite_errorcode", None)
            if errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and (
                "locked" not in str(exc)
            ):
                raise
            if time.monotonic() >= deadline:
                raise MigrationError(
                    "another Ghirbal process is initializing the database; "
                    "wait a moment and start again"
                ) from exc
            time.sleep(_WAL_RETRY_PAUSE_S)


def open_connection(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, check_same_thread=False)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
        # The preflight stays the FIRST schema-toucher: corruption must surface inside it, where it
        # is wrapped as a typed MigrationError with recovery guidance — a pragma placed before it
        # once surfaced the same corruption as a raw sqlite3.DatabaseError (gate regression).
        _preflight_upgrade(conn, db_path)
        # Durability policy (R-DATA-3), grouped: WAL journaling + FULL fsync-per-commit. FULL is
        # SQLite's compiled default — set EXPLICITLY so a build/env change can't silently weaken it.
        _switch_to_wal(conn)
        conn.execute("PRAGMA synchronous = FULL")
        apply_migrations(conn)
    except Exception:
        # A refused open must not LEAK the just-opened handle: on Windows it holds a file lock on
        # the very database the error tells the user to move aside (R-DATA-1, INV-4). The close is
        # best-effort cleanup — on a corrupt file it can itself raise, and that secondary failure
        # must never MASK the typed refusal being propagated (INV-4).
        with suppress(sqlite3.Error):
            conn.close()
        raise
    return conn
