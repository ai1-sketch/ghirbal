"""Open a SQLite connection with the shared operational policy — ONE place (R-DATA-1/3).

The scorecard repo and the rubric store are siblings that opened the connection identically: the
same ``check_same_thread=False`` (the connection is shared across the web server's worker threads,
serialized by each store's own lock), the same pragmas — safety (foreign keys), contention (busy
timeout), PII (secure_delete) and durability (WAL, synchronous=FULL, journal_size_limit) — and the
same forward-only migrations. That setup lived twice and could drift; it now lives here (SSOT audit,
2026-07-15). Every refusal to open is the ONE typed ``MigrationError``, with a path and a next step.

Everything here addresses the ``Database`` VALUE, never a bare path: a WAL database is a file set,
and an operation handed one member of it can only ever verify, measure or name that member (see
``database.py``, audit C17). ``Database`` enters this module at exactly two declared places — the
two store constructors — and ``tests/contract/test_database_file_set.py`` fails CI if a third
appears.
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import time
from contextlib import closing, suppress
from pathlib import Path
from typing import NoReturn

from ghirbal.adapters.outbound.persistence.database import Database
from ghirbal.adapters.outbound.persistence.migrations import (
    RECOVERY_GUIDANCE,
    SCHEMA_VERSION,
    apply_migrations,
    database_identity,
    is_busy_error,
    stored_version,
)
from ghirbal.domain.errors import GhirbalError

logger = logging.getLogger(__name__)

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
# How many disambiguated rollback names a single upgrade may try before refusing. Bounded on
# purpose: an unbounded fallback would answer "the folder is full of artifacts nobody owns" by
# quietly adding one more forever.
_MAX_BACKUP_CLAIMS = 8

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

    SCOPE, stated because the audit measured it: this checks the LOGICAL database SQLite assembled —
    the main file plus whatever it could recover from the -wal. It cannot see frames the -wal lost,
    because a lost frame is indistinguishable from a transaction that never happened. What bounds
    that is the other end: ``close_connection`` truncates the WAL, so a cleanly stopped database has
    no frames to lose (test_database_file_set.py pins both halves).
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


def _check_backup_headroom(conn: sqlite3.Connection, database: Database) -> None:
    required = _logical_size(conn) * _UPGRADE_SIZE_FACTOR + _BACKUP_MARGIN_BYTES
    available = shutil.disk_usage(database.folder).free
    if available >= required:
        return
    raise MigrationError(
        f"database migration needs {required} bytes free but only {available} are available; "
        "free disk space and retry."
    )


def _is_a_copy_of(candidate: Path, identity: int, version: int) -> bool:
    """Whether an existing .bak PROVES it is a copy of THIS database at THIS version.

    Unprovable is not "probably fine": an identity of 0 (a database built before the token existed),
    an unreadable file, a non-database, or a different recorded version all answer False, and the
    caller then claims a name of its own. The cost of a wrong False is one spare copy; the cost of a
    wrong True is migrating with no rollback artifact at all.
    """
    if identity == 0:
        return False
    try:
        uri = f"{candidate.resolve().as_uri()}?mode=ro"  # read-only: no -wal/-shm beside a backup
        with closing(sqlite3.connect(uri, uri=True)) as copy:
            return database_identity(copy) == identity and stored_version(copy) == version
    except (sqlite3.Error, OSError, ValueError, GhirbalError):
        return False


def _claim_backup_path(conn: sqlite3.Connection, database: Database) -> Path | None:
    """Claim a rollback artifact that IDENTIFIES this database, or yield to a rival's genuine copy.

    Two rules, and the second is the one a name alone could never give. (1) Whoever creates the name
    first owns it: two processes that both pre-read the same pending version both used to write
    here, and the loser — copying AFTER the winner committed — replaced the genuine pre-upgrade copy
    with a POST-upgrade one while both reported a clean start (measured ~10% of natural races,
    red-team). (2) An existing file is honoured ONLY if it proves it came from this database at this
    version. The old rule was "the name exists, so it is ours", and its own docstring asserted
    that could not go wrong; a stale ``.pre-v6.bak`` left beside a database RESTORED months later
    made the upgrade skip its backup entirely, while an artifact that looked like a rollback copy —
    holding a different candidate's data — sat next to the data being migrated (audit C17).
    """
    identity = database_identity(conn)
    version = stored_version(conn)
    for attempt in range(_MAX_BACKUP_CLAIMS):
        candidate = database.backup_for(SCHEMA_VERSION, attempt)
        try:
            os.close(os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except FileExistsError:
            if candidate.stat().st_size == 0:
                # An EMPTY file is not a backup — it is a claim whose process died before it could
                # copy anything. Honouring it would migrate with no rollback artifact while a .bak
                # sat beside the database looking like one, so take it over instead (R-DATA-1).
                return candidate
            if _is_a_copy_of(candidate, identity, version):
                return None  # a rival's genuine pre-upgrade copy: never clobbered, never re-taken
            continue  # someone else's artifact: leave it untouched and take a name of our own
        return candidate
    raise MigrationError(
        f"the pre-migration backup could not be named: {len(database.backups())} rollback artifacts"
        f" already sit beside {database.main.name} and none of them is a copy of this database;"
        " move the stale '.bak' files aside and start again"
    )


def _backup_database(conn: sqlite3.Connection, database: Database) -> None:
    backup_path = _claim_backup_path(conn, database)
    if backup_path is None:
        return
    try:
        # use closing(): a bare ``with sqlite3.connect(...)`` COMMITs but never CLOSES, leaking the
        # backup handle per upgrade (on Windows that can block moving the .bak aside). The online
        # backup API writes destination pages directly, so no commit is needed — and it copies the
        # LOGICAL database (main + un-checkpointed -wal), i.e. the whole set, by construction.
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


def _preflight_open(conn: sqlite3.Connection, database: Database) -> None:
    """Refuse to serve on a database that is damaged, unverifiable, or too big to upgrade safely."""
    try:
        if database.has_orphaned_wal():
            raise MigrationError(
                "the database file is empty but its '-wal' sibling still holds data, so the two "
                f"cannot be reassembled. {RECOVERY_GUIDANCE}"
            )
        if database.is_fresh():
            return
        _check_quick(conn)
        if stored_version(conn) >= SCHEMA_VERSION:
            return
        _check_integrity(conn)
        _check_backup_headroom(conn, database)
        _backup_database(conn, database)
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


def _refuse_open(database: Database, exc: Exception) -> NoReturn:
    raise MigrationError(
        f"could not open the database at {database.main}; check that the folder exists and is "
        "writable, that the disk is not full, and that no other program is holding the file"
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


def open_connection(database: Database) -> sqlite3.Connection:
    try:
        conn = sqlite3.connect(database.main, check_same_thread=False)
    except Exception as exc:  # noqa: BLE001 — POSITION, not taxonomy: it is re-raised typed below
        # A missing/unmounted folder, a ghirbal.db restored as a DIRECTORY, or a path carrying an
        # embedded NUL (a raw builtins ValueError, not a sqlite3.Error) failed here — outside every
        # guard — naming neither the path nor a next step, while a byte-corrupted file got a full
        # typed refusal. The boundary is POSITION, not one library's taxonomy (audit C42, R-ARCH-2).
        _refuse_open(database, exc)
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
        _preflight_open(conn, database)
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
        with suppress(Exception):
            conn.close()
        if not isinstance(exc, GhirbalError):
            # POSITION, not taxonomy (audit C42): everything raised inside this body that is not
            # ALREADY one of ours becomes the one typed refusal. Widening a tuple of driver classes
            # is what let this class come back in a fifth spelling.
            _refuse_open(database, exc)
        raise
    return conn


def close_connection(conn: sqlite3.Connection) -> None:
    """Stop cleanly — leaving the file SET at rest, not merely the handle closed (audit C17/C08).

    SQLite checkpoints on the LAST connection close, and Ghirbal holds two (the repo and the rubric
    store), so the first store to close left its frames in the -wal; a checkpoint that was BUSY or
    failed was skipped in silence. Two consequences, both measured: an erasure whose post-commit
    scrub had been DEFERRED stayed deferred forever, so the candidate's verbatim quotes survived a
    "clean" shutdown in the -wal (R-PII-1, audit C08); and a database at rest was still a multi-file
    set, so every frame in that -wal was one restore-the-.db-alone away from being lost (audit C17).
    Truncating here makes a cleanly stopped database ONE file — and reports what it could not
    finish, because an erasure may only claim what the bytes show (INV-4).
    """
    try:
        residue = int(conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0])
    except sqlite3.ProgrammingError:
        return  # already closed: a second close() is a no-op, not a fault (the port is idempotent)
    except (sqlite3.Error, ValueError):
        logger.warning("event=shutdown_checkpoint_failed")
    else:
        if residue:
            logger.warning("event=shutdown_checkpoint_deferred")
    # Best-effort like the refused-open cleanup above, and for the same reason: a failure to release
    # the handle must not mask the shutdown the caller asked for — but it is never silent (INV-4).
    try:
        conn.close()
    except Exception:  # noqa: BLE001 — a shutdown must not be aborted by its own cleanup
        logger.warning("event=connection_close_failed")
