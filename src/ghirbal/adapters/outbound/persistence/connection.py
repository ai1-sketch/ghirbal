"""Open a SQLite connection with the shared operational policy — ONE place (R-DATA-1/3).

The scorecard repo and the rubric store are siblings that opened the connection identically: the
same ``check_same_thread=False`` (the connection is shared across the web server's worker threads,
serialized by each store's own lock), the same pragmas — safety (foreign keys), contention (busy
timeout), PII (secure_delete) and durability (WAL, synchronous=FULL, journal_size_limit) — and the
same forward-only migrations. That setup lived twice and could drift; it now lives here (SSOT audit,
2026-07-15). Every refusal to open is the ONE typed ``MigrationError``, with a path and a next step.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import time
from contextlib import closing, suppress
from pathlib import Path
from typing import NoReturn

from ghirbal.adapters.outbound.persistence.migrations import (
    RECOVERY_GUIDANCE,
    SCHEMA_VERSION,
    apply_migrations,
    is_busy_error,
    stored_version,
)
from ghirbal.domain.errors import GhirbalError

_BUSY_TIMEOUT_MS = 5000  # wait, don't fail, on a brief write lock — suits a single-user local tool
# The delete->WAL CONVERSION takes an exclusive pager lock that BYPASSES busy_timeout (measured:
# it fails in ~0.4 ms while a normal write on the same connection waits out the full timeout), so
# the WAL switch gets its own bounded manual retry with the SAME budget (red-team, two-process).
_WAL_RETRY_BUDGET_MS = _BUSY_TIMEOUT_MS
_WAL_RETRY_PAUSE_S = 0.05
_BACKUP_MARGIN_BYTES = 16 * 1024 * 1024
# An upgrade needs THREE times the database on disk, not two: the .pre-vN.bak (1x), the rebuilt
# tables a v5/v6-shaped migration creates beside the originals (1x), and the WAL frames that hold
# those new pages until the single migration transaction COMMITs and can finally checkpoint (1x).
# Budgeting only backup+rebuild under-counted the measured peak by 1.47x on a 410 MB database, so
# the gate passed and the upgrade then died mid-rebuild on the exact full disk it exists to prevent.
_UPGRADE_SIZE_FACTOR = 3

LOCAL_OWNER = "local"


class MigrationError(GhirbalError):
    """A database upgrade could not start safely (R-DATA-1)."""


def _refuse_damaged(check: str) -> NoReturn:
    raise MigrationError(f"database {check} check failed; refusing to open. {RECOVERY_GUIDANCE}")


def _check_quick(conn: sqlite3.Connection) -> None:
    """A bounded corruption check on EVERY open, not only when an upgrade is pending (R-DATA-1).

    ``_check_integrity`` sat behind the upgrade branch, so a database already at the current version
    was never checked at all. A malformed image therefore opened SILENTLY, served rows, and accepted
    60 more scorecards before failing at an arbitrary later read — and the operator reaches that
    state by following this app's own (now corrected) recovery advice, or by restoring a .db over a
    live -wal (red-team). ``quick_check`` is the cheap form (measured ~23 ms on a 12.5 MB,
    3000-scorecard database — a rounding error beside a model load), and it is the whole difference
    between a typed refusal now and silent data loss later (INV-4).
    """
    if conn.execute("PRAGMA quick_check(1)").fetchall() != [("ok",)]:
        _refuse_damaged("quick")


def _check_integrity(conn: sqlite3.Connection) -> None:
    if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        _refuse_damaged("integrity")


def _logical_size(conn: sqlite3.Connection) -> int:
    """The size of the DATABASE — which is not the size of ghirbal.db (R-DATA-1).

    ``conn.backup`` copies the LOGICAL database: the main file plus everything still sitting in an
    un-checkpointed -wal. Measuring ``db_path.stat().st_size`` under-counted without bound — after a
    crashed overnight batch the red-team measured a 4 KB main file, a 50 MB WAL, a 50 MB backup, and
    a gate that demanded 16 MB free. page_count x page_size is the WAL-recovered logical size by
    construction, and needs no filename arithmetic.
    """
    page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
    page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
    return page_count * page_size


def _check_backup_headroom(conn: sqlite3.Connection, db_path: Path) -> None:
    required = _logical_size(conn) * _UPGRADE_SIZE_FACTOR + _BACKUP_MARGIN_BYTES
    available = shutil.disk_usage(db_path.parent).free
    if available >= required:
        return
    raise MigrationError(
        f"database migration needs {required} bytes free but only {available} are available; "
        "free disk space and retry."
    )


def _claim_backup_path(db_path: Path) -> Path | None:
    """Claim ``<db>.pre-vN.bak`` ATOMICALLY, or report that someone already owns it.

    Two processes that both pre-read the same pending version both used to write here — and the
    loser, whose copy is taken AFTER the winner committed the upgrade, overwrote the genuine
    pre-upgrade copy with a POST-upgrade one while both reported a clean start (measured ~10% of
    natural races, red-team). The rollback artifact the refusal messages point at must never be
    clobbered: whoever creates the name first owns it, and a second claimant simply skips — its own
    copy would be the worthless one. An EXISTING .bak can only be a pre-vN copy, because a database
    already at vN returns from the preflight long before this runs.
    """
    backup_path = db_path.with_name(f"{db_path.name}.pre-v{SCHEMA_VERSION}.bak")
    try:
        os.close(os.open(backup_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        if backup_path.stat().st_size > 0:
            return None
        # An EMPTY file is not a backup — it is a claim whose process died before it could copy
        # anything. Treating it as owned would migrate with no rollback artifact at all while a
        # .bak sat beside the database looking like one, so take it over instead (R-DATA-1).
    return backup_path


def _backup_database(conn: sqlite3.Connection, db_path: Path) -> None:
    backup_path = _claim_backup_path(db_path)
    if backup_path is None:
        return
    try:
        # use closing(): a bare ``with sqlite3.connect(...)`` COMMITs but never CLOSES, leaking the
        # backup handle per upgrade (on Windows that can block moving the .bak aside). The online
        # backup API writes destination pages directly, so no commit is needed.
        with closing(sqlite3.connect(backup_path)) as destination:
            conn.backup(destination)
    except sqlite3.Error as exc:
        # A half-written copy must not squat the claimed name and block the next attempt's real
        # backup — and it is not a rollback artifact anyone should trust.
        with suppress(OSError):
            backup_path.unlink()
        raise MigrationError(
            f"could not create the pre-migration backup at {backup_path}; refusing to migrate"
        ) from exc


def _preflight_open(conn: sqlite3.Connection, db_path: Path) -> None:
    """Refuse to serve on a database that is damaged, unverifiable, or too big to upgrade safely."""
    try:
        if db_path.stat().st_size == 0:
            return
        _check_quick(conn)
        if stored_version(conn) >= SCHEMA_VERSION:
            return
        _check_integrity(conn)
        _check_backup_headroom(conn, db_path)
        _backup_database(conn, db_path)
    except sqlite3.Error as exc:
        raise MigrationError(
            f"database migration preflight failed; refusing to open. {RECOVERY_GUIDANCE}"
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
            # Contention is the ONE retryable case; anything else is a real failure — surface it
            # untouched. The classification is shared with the migration apply (``is_busy_error``)
            # so the two lock paths cannot drift into "one typed, one raw" again (red-team).
            if not is_busy_error(exc):
                raise
            if time.monotonic() >= deadline:
                raise MigrationError(
                    "another Ghirbal process is initializing the database; "
                    "wait a moment and start again"
                ) from exc
            time.sleep(_WAL_RETRY_PAUSE_S)


def _refuse_open(db_path: Path, exc: sqlite3.Error) -> NoReturn:
    raise MigrationError(
        f"could not open the database at {db_path}; check that the folder exists and is writable, "
        "that the disk is not full, and that no other program is holding the file"
    ) from exc


def _check_writable(conn: sqlite3.Connection) -> None:
    """Prove the database can actually RECORD a result before the app reports itself healthy.

    A read-only file — restored from an archive, copied off read-only media, or given the read-only
    attribute by a sync tool — opens and READS perfectly: nothing on the open path writes when the
    schema is already current, so Ghirbal started, looked healthy, spent the model time on a whole
    batch, and only discovered at save that nothing could be stored (red-team). Writing
    ``user_version`` back with the value it already has is a semantic no-op on the one header field
    SQLite reserves for the application; its only purpose is to make the write attempt NOW, honestly
    (INV-4). Contention is not read-only — a BUSY here proves some other writer holds the lock, i.e.
    that the file IS writable, so it is tolerated rather than turned into a startup refusal.
    """
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    try:
        conn.execute(f"PRAGMA user_version = {version}")  # no bind parameters in a PRAGMA
    except sqlite3.OperationalError as exc:
        if is_busy_error(exc):
            return
        if not str(getattr(exc, "sqlite_errorname", "")).startswith("SQLITE_READONLY"):
            raise
        raise MigrationError(
            "the database file is read-only, so Ghirbal cannot record any result; make it "
            "writable (or restore it to a writable folder) and start again"
        ) from exc


def open_connection(db_path: Path) -> sqlite3.Connection:
    try:
        conn = sqlite3.connect(db_path, check_same_thread=False)
    except sqlite3.Error as exc:
        # A missing/unmounted folder, or a ghirbal.db restored as a DIRECTORY, failed here — outside
        # every guard — as a raw sqlite3.OperationalError naming neither the path nor a next step,
        # while a byte-corrupted file got a full typed refusal (red-team, R-ARCH-2).
        _refuse_open(db_path, exc)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
        # PII policy (R-PII-1, INV-1), set BEFORE any write path can free a page: SQLite's default
        # leaves a deleted row's bytes intact in the freelist, so DELETE /scorecard — the product's
        # one erasure action — left the candidate's verbatim CV quotes recoverable from ghirbal.db
        # with `strings`, forever (red-team, nine reproductions). secure_delete zero-fills freed
        # content instead; the cost is irrelevant for a single-user local tool.
        conn.execute("PRAGMA secure_delete = ON")
        # The preflight stays the FIRST schema-toucher: corruption must surface inside it, where it
        # is wrapped as a typed MigrationError with recovery guidance — a pragma placed before it
        # once surfaced the same corruption as a raw sqlite3.DatabaseError (gate regression).
        _preflight_open(conn, db_path)
        # Durability policy (R-DATA-3), grouped: WAL journaling + FULL fsync-per-commit. FULL is
        # SQLite's compiled default — set EXPLICITLY so a build/env change can't silently weaken it.
        _switch_to_wal(conn)
        conn.execute("PRAGMA synchronous = FULL")
        # Truncate the WAL at every checkpoint instead of keeping its high-water mark for the life
        # of the process (measured: one concurrent external reader inflated it to 117 MB, and it
        # never shrank). It also keeps stale frames — which carry CV evidence verbatim — from
        # lingering past the tail of the live WAL (R-PII-1).
        conn.execute("PRAGMA journal_size_limit = 0")
        apply_migrations(conn)
        _check_writable(conn)
    except Exception as exc:
        # A refused open must not LEAK the just-opened handle: on Windows it holds a file lock on
        # the very database the error tells the user to move aside (R-DATA-1, INV-4). The close is
        # best-effort cleanup — on a corrupt file it can itself raise, and that secondary failure
        # must never MASK the typed refusal being propagated (INV-4).
        with suppress(sqlite3.Error):
            conn.close()
        if isinstance(exc, sqlite3.Error):
            _refuse_open(db_path, exc)  # the pragmas + the WAL switch's non-contention failures
        raise
    return conn
