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
import sqlite3
from typing import NoReturn

_MIGRATIONS: tuple[str, ...] = (
    # v1 — the scorecards table (append-only; the full card is a schema-versioned JSON payload).
    # cv_id/created_at/needs_review/coverage_percent and idx_scorecards_cv_id are promoted for
    # operator inspection (sqlite CLI) and an anticipated per-CV scorecard-history view; no code
    # path queries them at HEAD (the reader is the id-PK lookup) — a recorded, low-cost seam, not
    # silent freight (H-6). Removal would cost a fresh migration, so it stays until a reader lands.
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


def _refuse(message: str) -> NoReturn:
    """Refuse to open, raising the ONE typed error every refuse-to-open path shares (R-CODE-3).

    A caller catches a single MigrationError, never RuntimeError here vs MigrationError in the
    preflight/WAL guards (R-ARCH-2). MigrationError is defined in connection.py, which imports THIS
    module — a one-way edge — so it is referenced through a deferred import, not a module-level one.
    """
    from ghirbal.adapters.outbound.persistence.connection import MigrationError  # noqa: PLC0415

    raise MigrationError(message)


def _verified_stored_version(conn: sqlite3.Connection) -> int:
    """Read the stored schema version, verifying every applied migration's checksum (R-DATA-1)."""
    row = conn.execute("SELECT version, checksums FROM schema_meta WHERE id = 0").fetchone()
    current = int(row[0]) if row else 0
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
            f"be verified. Restore from a backup, or move the database file aside to start fresh."
        )
    for index in range(current):
        if applied[index] != _checksum(_MIGRATIONS[index]):
            _refuse(
                f"migration v{index + 1} checksum mismatch — this database was built by another "
                f"version. Restore from a backup, or move the database file aside to start fresh."
            )
    return current


def apply_migrations(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_meta ("
        "  id INTEGER PRIMARY KEY CHECK (id = 0),"
        "  version INTEGER NOT NULL,"
        "  checksums TEXT NOT NULL DEFAULT ''"
        ")"
    )
    current = _verified_stored_version(conn)
    if current == SCHEMA_VERSION:
        return  # up to date, every prior migration checksum-verified — nothing to apply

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
        recheck = _verified_stored_version(conn)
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
