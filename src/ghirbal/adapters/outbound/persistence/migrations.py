"""Forward-only, numbered, checksummed SQLite migrations (R-DATA-1).

A repeated open is safe via the VERSION GATE (a migration whose number is already applied is
skipped), NOT via statement idempotency: the v3/v4 ``ALTER TABLE ... ADD COLUMN`` statements and the
v5/v6 table rebuilds (``DROP``/``RENAME``) are not idempotent — so the apply takes its write lock up
front (``BEGIN IMMEDIATE``) and re-reads the version under it; a racing second open serializes on
the lock, finds the work already done, and returns cleanly.
The v1/v2 table CREATEs use ``IF NOT EXISTS``; rebuild CREATEs deliberately do not — they run once
under the version gate, and the atomic apply rolls a crash back without a stale replacement table.
``schema_meta`` is a single row; the database refuses to open under a build older than its schema;
and a released migration is never edited — an edit is detected as a checksum mismatch on open.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from typing import NoReturn

_MIGRATIONS: tuple[str, ...] = (
    # v1 — the scorecards table (append-only; the full card is a schema-versioned JSON payload).
    # needs_review/coverage_percent DO have a reader: SqliteScorecardRepository.get selects them and
    # cross-checks them against the payload they were written from (_check_promoted_columns, INV-9).
    # cv_id and idx_scorecards_cv_id got theirs in the erasure audit: delete() counts the OTHER rows
    # holding the same CV so it can report what it did not reach (_report_residue, audit C08).
    # created_at is the one still promoted only for operator inspection (sqlite CLI) — a recorded,
    # low-cost seam, not silent freight (H-6); removal would cost a fresh migration, so it stays.
    """
    CREATE TABLE IF NOT EXISTS scorecards (
        id               TEXT PRIMARY KEY,
        cv_id            TEXT    NOT NULL,
        created_at       TEXT    NOT NULL,
        schema_version   INTEGER NOT NULL,
        needs_review     INTEGER NOT NULL,
        coverage_percent REAL,
        payload_json     TEXT    NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_scorecards_cv_id ON scorecards (cv_id);
    """,
    # v2 — the rubrics table: server-side approval state keyed by content-hash version
    # (ADR-0016). The requirements are a JSON payload; ``approved`` is the INV-8 gate.
    """
    CREATE TABLE IF NOT EXISTS rubrics (
        version      TEXT PRIMARY KEY,
        approved     INTEGER NOT NULL DEFAULT 0,
        created_at   TEXT    NOT NULL,
        payload_json TEXT    NOT NULL
    );
    """,
    # v3 — the job description a rubric was written against, carried as judging CONTEXT, plus
    # whether that JD itself tried to instruct the model (ADR-0022). Columns rather than a payload
    # reshape: the reader needs no shape-dispatch, and an existing row simply defaults to "no JD",
    # which is exactly what it was scored with. `jd_context` is part of the version hash, so a
    # rubric that failed to persist it would no longer hash to its own version and be rejected on
    # read — the column and the hash cannot drift apart in silence (INV-6).
    """
    ALTER TABLE rubrics ADD COLUMN jd_context TEXT NOT NULL DEFAULT '';
    ALTER TABLE rubrics ADD COLUMN injection_suspected INTEGER NOT NULL DEFAULT 0;
    """,
    # v4 -- owner/session seam (R-ARCH-12, ADR-0011). One owner today; the column exists so
    # multi-device/multi-user is an adapter+config change later, not a schema rewrite. Pure ADD
    # COLUMN with a CONSTANT default and NO REFERENCES clause: legal + safe under foreign_keys=ON,
    # SQLite backfills every existing row with the default in-place. owner_key is operational
    # routing metadata (like approved/created_at), never in any content hash or payload. NOTE: on
    # the rubrics table the column alone does NOT owner-scope it -- its PK is the content-hash
    # `version`, so a second owner's identical content would collide; v5 rebuilds it composite.
    """
    ALTER TABLE scorecards ADD COLUMN owner_key TEXT NOT NULL DEFAULT 'local';
    ALTER TABLE rubrics    ADD COLUMN owner_key TEXT NOT NULL DEFAULT 'local';
    """,
    # v5 -- make the rubrics seam REAL (R-ARCH-12; Codex + correctness red-team). v4 tagged rows
    # with owner_key, but the PK is the content-hash `version`; a second owner saving identical
    # content collided on it, its INSERT OR IGNORE was dropped, and its owner-scoped get() then
    # found nothing -- inert for rubrics. A composite PK can't be added in place, so REBUILD with
    # PRIMARY KEY (owner_key, version). Each owner then owns its own approval row (INV-8); re-saving
    # identical content within ONE owner stays idempotent (ADR-0016). No FK/view/trigger references
    # rubrics, so the DROP is safe; scorecards need no rebuild (uuid PK, already collision-free).
    """
    CREATE TABLE rubrics_v5 (
        version             TEXT    NOT NULL,
        approved            INTEGER NOT NULL DEFAULT 0,
        created_at          TEXT    NOT NULL,
        payload_json        TEXT    NOT NULL,
        jd_context          TEXT    NOT NULL DEFAULT '',
        injection_suspected INTEGER NOT NULL DEFAULT 0,
        owner_key           TEXT    NOT NULL DEFAULT 'local',
        PRIMARY KEY (owner_key, version)
    );
    INSERT INTO rubrics_v5
        (version, approved, created_at, payload_json, jd_context, injection_suspected, owner_key)
    SELECT version, approved, created_at, payload_json, jd_context, injection_suspected, owner_key
    FROM rubrics;
    DROP TABLE rubrics;
    ALTER TABLE rubrics_v5 RENAME TO rubrics;
    """,
    # v6 -- enforce the INV-8 approval gate in storage as well as at the read boundary. SQLite
    # cannot add a CHECK in place, so rebuild without changing v5's composite owner/version key.
    # The copy accepts every legitimate historical 0/1 row; an out-of-domain value aborts the
    # enclosing migration transaction instead of being laundered into human approval (R-DATA-1/3).
    """
    CREATE TABLE rubrics_v6 (
        version             TEXT    NOT NULL,
        approved            INTEGER NOT NULL DEFAULT 0 CHECK (approved IN (0, 1)),
        created_at          TEXT    NOT NULL,
        payload_json        TEXT    NOT NULL,
        jd_context          TEXT    NOT NULL DEFAULT '',
        injection_suspected INTEGER NOT NULL DEFAULT 0,
        owner_key           TEXT    NOT NULL DEFAULT 'local',
        PRIMARY KEY (owner_key, version)
    );
    INSERT INTO rubrics_v6
        (version, approved, created_at, payload_json, jd_context, injection_suspected, owner_key)
    SELECT version, approved, created_at, payload_json, jd_context, injection_suspected, owner_key
    FROM rubrics;
    DROP TABLE rubrics;
    ALTER TABLE rubrics_v6 RENAME TO rubrics;
    """,
)

SCHEMA_VERSION = len(_MIGRATIONS)

# The ONE recovery sentence every refuse-to-open shares (SSOT — it lived as four near-copies).
# It names the SIBLINGS deliberately: a WAL database is THREE files, and until a checkpoint runs the
# newest scorecards live ONLY in the -wal. An operator who followed the old wording ("move the
# database file aside") moved ghirbal.db alone and destroyed every un-checkpointed scorecard —
# measured 30/30 lost, with the preserved copy a 4 KB stub holding no tables (red-team, INV-4).
RECOVERY_GUIDANCE = (
    "Restore from a backup, or move the database file aside TOGETHER with its '-wal' and '-shm' "
    "siblings — they are one database, and moving the .db alone discards recent scorecards."
)


def _checksum(sql: str) -> str:
    return hashlib.sha256(sql.encode("utf-8")).hexdigest()


def _statements(script: str) -> list[str]:
    """Split a migration into individual statements for the atomic apply below.

    ``executescript`` can't be used — it auto-COMMITs before the version bump could join the same
    transaction. AUTHORING REQUIREMENT: no ``;`` inside a string literal, SQL comment, or trigger
    body, or this naive split shreds the statement. Enforced on every fresh-DB open (the migration
    tests execute exactly this path); the split leaves each migration's CHECKSUM unchanged.
    """
    return [statement.strip() for statement in script.split(";") if statement.strip()]


def _refuse(message: str, cause: BaseException | None = None) -> NoReturn:
    """Refuse to open, raising the ONE typed error every refuse-to-open path shares (R-CODE-3).

    A caller catches a single MigrationError, never RuntimeError here vs MigrationError in the
    preflight/WAL guards (R-ARCH-2). MigrationError is defined in connection.py, which imports THIS
    module — a one-way edge — so it is referenced through a deferred import, not a module-level one.
    ``cause`` keeps the driver exception attached when a refusal WRAPS one, so the operator gets the
    actionable sentence and a maintainer still gets the underlying sqlite error (R-CODE-3).
    """
    from ghirbal.adapters.outbound.persistence.connection import MigrationError  # noqa: PLC0415

    raise MigrationError(message) from cause


def is_busy_error(exc: sqlite3.Error) -> bool:
    """Whether a sqlite failure is lock CONTENTION (wait and retry) rather than a real fault.

    Classify by the sqlite error CODE — the robust axis; message wording varies by build/locale. The
    message check stays as a fallback for exceptions carrying no code (a hand-raised error in a
    test). SHARED by the WAL switch and the migration apply: those two lock paths drifted into
    "one typed refusal, one raw OperationalError" once already (red-team), and one predicate is what
    stops them drifting again (R-CODE-2).
    """
    errorcode = getattr(exc, "sqlite_errorcode", None)
    return errorcode in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or "locked" in str(exc)


def database_identity(conn: sqlite3.Connection) -> int:
    """This database's own identity token — ``0`` means it has none (R-DATA-1, audit C17).

    Kept in the one header field SQLite reserves for the application and never uses itself, so it
    costs no column and no migration — and ``conn.backup`` copies the header verbatim, which is
    precisely what makes it usable as proof of ORIGIN for a rollback copy. It is an operational
    nonce, not a secret: nothing authenticates with it and nothing is hidden by it.
    """
    return int(conn.execute("PRAGMA application_id").fetchone()[0])


def _stamp_identity(conn: sqlite3.Connection) -> None:
    """Give a database its identity ONCE, inside the caller's migration transaction (R-DATA-1).

    Every database that is built or upgraded by this build gets a token, and never a second one: an
    identity that changed would prove nothing about a copy taken before it changed. Written under
    the same BEGIN IMMEDIATE as the schema itself, so it lands with the schema or not at all.
    """
    if database_identity(conn) == 0:
        # No bind parameters in a PRAGMA, so the only value safe to splice into one is a number this
        # line produced itself (INV-9, "parameterized SQL only"). Non-zero: 0 means "no identity".
        conn.execute(f"PRAGMA application_id = {secrets.randbits(31) or 1}")


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()
        is not None
    )


def stored_version(conn: sqlite3.Connection) -> int:
    """The VERIFIED schema version of this database — the ONE reader every caller shares (R-DATA-1).

    ``0`` means "nothing of ours is here yet": no ``schema_meta``, and no Ghirbal table either — a
    fresh file, or one whose first-ever open crashed before any migration could commit. Every other
    answer is verified before it is returned. The preflight used to read the same row through a
    SECOND, unverified reader and arm the whole R-DATA-1 safety net (integrity check, disk check,
    backup) from it, so a hand-edited version bypassed the guards the checksums exist to provide
    (SSOT red-team). There is now one reader and one set of rules.
    """
    current = _verified_stored_version(conn) if _has_table(conn, "schema_meta") else 0
    if current == 0 and any(_has_table(conn, name) for name in ("scorecards", "rubrics")):
        # Tables but no version: the plan would start at v1 and re-run ``ALTER TABLE ADD COLUMN``
        # against columns that already exist, raising "duplicate column name" on THIS and every
        # future open, forever, with no guidance (red-team). Refuse once, actionably, instead.
        _refuse(
            "the database holds Ghirbal tables but records no schema version, so the schema it "
            f"actually has cannot be established. {RECOVERY_GUIDANCE}"
        )
    return current


def _version_number(raw: object) -> int:
    """Validate the stored version instead of coercing it (R-DATA-1, INV-9).

    SQLite's INTEGER affinity happily stores ``'abc'`` or ``3.7`` here. ``int(row[0])`` then either
    raised a bare ValueError out of a function whose whole job is typed refusals, or silently
    truncated 3.7 -> 3 and planned an upgrade from a version the database never had; a negative
    value made the checksum loop ``range(current)`` verify nothing at all (red-team).
    """
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        _refuse(
            "the database records an invalid schema version, so it cannot be verified. "
            f"{RECOVERY_GUIDANCE}"
        )
    return raw


def _verified_stored_version(conn: sqlite3.Connection) -> int:
    """Read the stored schema version, verifying every applied migration's checksum (R-DATA-1)."""
    row = conn.execute("SELECT version, checksums FROM schema_meta WHERE id = 0").fetchone()
    current = _version_number(row[0]) if row else 0
    applied: list[str] = str(row[1]).split("\n") if row and row[1] else []

    if current > SCHEMA_VERSION:
        _refuse(
            f"database schema v{current} is newer than this build "
            f"(v{SCHEMA_VERSION}); refusing to open"
        )
    if current > len(applied):
        # A versioned DB whose checksums are missing/short cannot have its base schema verified.
        # Refuse rather than silently skip the tamper guard and upgrade an unknown shape (R-DATA-1).
        # Actionable: a refuse-to-open must not be a dead end for the operator's own data.
        _refuse(
            f"database claims schema v{current} but its migration checksums are missing; it cannot "
            f"be verified. {RECOVERY_GUIDANCE}"
        )
    for index in range(current):
        if applied[index] != _checksum(_MIGRATIONS[index]):
            _refuse(
                f"migration v{index + 1} checksum mismatch — this database was built by another "
                f"version. {RECOVERY_GUIDANCE}"
            )
    return current


def _refuse_sqlite_failure(exc: sqlite3.Error) -> NoReturn:
    """Map a driver failure in the apply stage onto the module's ONE typed error (R-ARCH-2).

    This stage was the last untyped path in the whole adapter: a rival process's write lock, a
    read-only file and a full disk each escaped as a raw ``sqlite3.OperationalError`` with no
    recovery guidance — one call after ``_switch_to_wal`` was hardened for the identical condition,
    and against this module's own docstring promise that a caller catches a single MigrationError
    (red-team, three reproductions). The classification is by error CODE, and every branch ends in
    an action the operator can actually take.
    """
    if is_busy_error(exc):
        _refuse("another Ghirbal process is upgrading the database; close it and start again", exc)
    errorname = str(getattr(exc, "sqlite_errorname", ""))
    if errorname.startswith("SQLITE_READONLY"):
        _refuse(
            "the database file is read-only, so the upgrade could not be written; make it "
            "writable (or restore it to a writable folder) and start again",
            exc,
        )
    if errorname.startswith("SQLITE_FULL"):
        _refuse(
            "the disk filled during the database upgrade; free space and start again — the "
            "upgrade rolled back, so your data is unchanged",
            exc,
        )
    _refuse(f"the database upgrade could not be completed. {RECOVERY_GUIDANCE}", exc)


def apply_migrations(conn: sqlite3.Connection) -> None:
    """Bring the database up to SCHEMA_VERSION atomically, or refuse with a typed error."""
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_meta ("
            "  id INTEGER PRIMARY KEY CHECK (id = 0),"
            "  version INTEGER NOT NULL,"
            "  checksums TEXT NOT NULL DEFAULT ''"
            ")"
        )
        current = stored_version(conn)
        if current == SCHEMA_VERSION:
            return  # up to date, every prior migration checksum-verified — nothing to apply
        _apply_pending(conn, current)
    except sqlite3.Error as exc:
        _refuse_sqlite_failure(exc)


def _apply_pending(conn: sqlite3.Connection, current: int) -> None:
    checksums = "\n".join(_checksum(migration) for migration in _MIGRATIONS)
    pending = [
        statement
        for index in range(current, SCHEMA_VERSION)
        for statement in _statements(_MIGRATIONS[index])
    ]
    # ATOMIC (R-DATA-1): the pending DDL and the version bump commit together or not at all. A
    # half-applied, non-idempotent ADD COLUMN would raise "duplicate column" forever and brick a DB
    # with real scorecards. isolation_level=None so the BEGIN/COMMIT boundary is ours, not the
    # driver's implicit one (which auto-commits before DDL, defeating atomicity).
    prior_isolation = conn.isolation_level
    conn.isolation_level = None
    try:
        # RACE-PROOF: IMMEDIATE takes the write lock up front and the version is RE-READ under it,
        # so two simultaneously-launching processes serialize here — the loser finds the winner's
        # committed work instead of colliding mid-DDL (correct by construction, not by rollback).
        # The re-read goes through the CHECKSUM-VERIFYING reader: trusting the rival's bare version
        # number was the one success path that skipped verification (red-team) — every successful
        # open must prove the schema it serves on was built by this build's migrations (R-DATA-1).
        conn.execute("BEGIN IMMEDIATE")
        recheck = stored_version(conn)
        if recheck == SCHEMA_VERSION:
            conn.execute("COMMIT")
            return  # another process won the upgrade race — verified, nothing left to apply
        if recheck != current:
            # Any OTHER movement means the plan above is stale; refuse rather than apply it (INV-4).
            _refuse(
                f"database schema moved from v{current} to v{recheck} while an upgrade was "
                "starting; close the other Ghirbal process and retry"
            )
        for statement in pending:
            conn.execute(statement)
        _stamp_identity(conn)
        conn.execute(
            "INSERT INTO schema_meta (id, version, checksums) VALUES (0, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET version = excluded.version, "
            "checksums = excluded.checksums",
            (SCHEMA_VERSION, checksums),
        )
        conn.execute("COMMIT")
    except Exception:
        # A full-disk / IO error makes SQLite auto-roll-back, so guard the explicit ROLLBACK or it
        # raises "no transaction is active" and masks the real cause (R-CODE-3, INV-4).
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.isolation_level = prior_isolation
