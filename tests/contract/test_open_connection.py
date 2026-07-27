"""The shared open policy: the pragmas it pins, and every way it refuses to open (R-DATA-1).

A refused open is ALWAYS the one typed ``MigrationError`` carrying a next step — whether the fault
is a racing WAL conversion, a rival's write lock, a damaged image, an unopenable path, a read-only
file, or a version that cannot be verified. The WAL story below is the one that came first.

The delete->WAL conversion takes an exclusive pager lock that BYPASSES busy_timeout (red-team,
measured: it fails in ~0.4 ms while a normal write on the same connection honors the full 5 s
budget). A simultaneous first open therefore crashed the losing process with a raw untyped
"database is locked" ~25% of the time — before the migration transaction's own race protection
could even engage. ``_switch_to_wal`` closes that gap: bounded retry with the same budget the busy
handler gets, then a typed refusal. Measured post-fix: 12 two-process rounds, 24/24 clean opens.
"""

from __future__ import annotations

import os
import sqlite3
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest

from ghirbal.adapters.outbound.persistence import connection as C
from ghirbal.adapters.outbound.persistence import migrations as M
from ghirbal.adapters.outbound.persistence.connection import MigrationError, open_connection
from ghirbal.adapters.outbound.persistence.database import Database


def test_the_wal_switch_rides_out_a_racing_conversion_lock(tmp_path: Path) -> None:
    # A winner's finished conversion makes the loser's next attempt an instant no-op — so a
    # transient lock must be retried, never crashed on.
    real = sqlite3.connect(tmp_path / "wal.db")

    class LockedTwice:
        locked = 2

        def execute(self, sql: str) -> sqlite3.Cursor:
            if LockedTwice.locked:
                LockedTwice.locked -= 1
                raise sqlite3.OperationalError("database is locked")
            return real.execute(sql)

    C._switch_to_wal(cast(sqlite3.Connection, LockedTwice()))  # survives the transient lock
    assert real.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    real.close()


def test_a_wal_lock_that_never_clears_is_a_typed_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Budget exhausted -> a typed, actionable refusal — never the raw untyped OperationalError
    # that used to escape all the way out of __main__ (INV-4).
    monkeypatch.setattr(C, "_WAL_RETRY_BUDGET_MS", 1)
    monkeypatch.setattr(C, "_WAL_RETRY_PAUSE_S", 0.0)

    class AlwaysLocked:
        def execute(self, sql: str) -> sqlite3.Cursor:
            raise sqlite3.OperationalError("database is locked")

    with pytest.raises(MigrationError, match="another Ghirbal process"):
        C._switch_to_wal(cast(sqlite3.Connection, AlwaysLocked()))


def test_refuses_to_open_a_schema_newer_than_this_build(tmp_path: Path) -> None:
    # R-DATA-1 [P0]: a DB written by a NEWER build, opened under old code, could silently misread or
    # corrupt real scorecard data — the app must refuse. This was the ONLY refusal path with zero
    # coverage; freeze a valid, fully-migrated DB, then bump its recorded version past this build.
    db = tmp_path / "newer.db"
    open_connection(Database(db)).close()  # a real DB: every migration applied, checksums valid
    forged = sqlite3.connect(db)
    forged.execute("UPDATE schema_meta SET version = ? WHERE id = 0", (M.SCHEMA_VERSION + 1,))
    forged.commit()
    forged.close()

    with pytest.raises(MigrationError, match="newer than this build"):
        open_connection(Database(db))

    # The refusal touches nothing: the recorded version is left exactly as forged, not downgraded.
    after = sqlite3.connect(db)
    assert after.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone() == (
        M.SCHEMA_VERSION + 1,
    )
    after.close()


def test_the_open_policy_pins_every_pragma_it_declares(tmp_path: Path) -> None:
    # The module docstring names five policies; only journal_mode had a test, so flipping
    # `synchronous = FULL` to OFF passed the entire suite (mutation red-team) — and the line whose
    # whole justification is "so a build/env change can't silently weaken it" was protected by
    # nothing. Pin the policy, not a third of it: durability (R-DATA-3), contention, and the
    # PII pragmas that make DELETE /scorecard an erasure rather than a hide (R-PII-1).
    conn = open_connection(Database(tmp_path / "policy.db"))
    pragmas = {
        "journal_mode": "wal",
        "synchronous": 2,  # FULL — fsync per commit
        "busy_timeout": C._BUSY_TIMEOUT_MS,
        "foreign_keys": 1,
        "secure_delete": 1,  # zero-fill freed content instead of leaving CV quotes in free pages
        "journal_size_limit": 0,  # truncate the WAL at each checkpoint: bounded, no stale frames
    }
    for pragma, expected in pragmas.items():
        assert conn.execute(f"PRAGMA {pragma}").fetchone()[0] == expected, pragma
    conn.close()


def test_every_refusal_names_the_wal_siblings_not_just_the_db_file(tmp_path: Path) -> None:
    # The in-product recovery sentence used to say "move the database file aside", so an operator
    # following it at the moment of crisis moved ghirbal.db alone and destroyed every scorecard
    # still living in the -wal (measured 30/30 lost, red-team). The three files are ONE database and
    # the message must say so — from a single constant, so the four refusal sites cannot drift.
    assert "-wal" in M.RECOVERY_GUIDANCE and "-shm" in M.RECOVERY_GUIDANCE
    db = tmp_path / "forged.db"
    conn = sqlite3.connect(db)
    conn.executescript(M._MIGRATIONS[0])
    conn.execute(
        "CREATE TABLE schema_meta (id INTEGER PRIMARY KEY CHECK (id = 0),"
        " version INTEGER NOT NULL, checksums TEXT NOT NULL DEFAULT '')"
    )
    conn.execute(
        "INSERT INTO schema_meta (id, version, checksums) VALUES (0, ?, '')", (M.SCHEMA_VERSION,)
    )
    conn.commit()
    conn.close()

    with pytest.raises(MigrationError) as error:
        open_connection(Database(db))
    assert "-wal" in str(error.value)


def test_a_damaged_database_at_the_current_version_is_refused_on_open(tmp_path: Path) -> None:
    # The integrity check only ever ran when an UPGRADE was pending, so a malformed image at the
    # current version opened silently, served rows, and accepted 60 more scorecards before failing
    # at an arbitrary later read (red-team). Damage a DATA page — the schema still reads perfectly,
    # which is exactly why this shape used to sail through — so the open must now refuse (INV-4).
    db = tmp_path / "malformed.db"
    conn = open_connection(Database(db))
    for index in range(200):
        conn.execute(
            "INSERT INTO scorecards VALUES (?, ?, 'now', 1, 0, 50.0, ?, 'local')",
            (f"id{index}", f"cv{index}", '{"x": "' + "y" * 200 + '"}'),
        )
    conn.commit()
    conn.close()
    raw = bytearray(db.read_bytes())
    page_size = int.from_bytes(raw[16:18], "big")
    for offset in range(4 * page_size, 4 * page_size + 200):  # a leaf page of the scorecards table
        raw[offset] ^= 0xFF
    db.write_bytes(bytes(raw))
    reader = sqlite3.connect(db)  # the schema is intact: pre-fix, this database "opened cleanly"
    assert reader.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone() is not None
    reader.close()

    with pytest.raises(MigrationError, match="quick check failed"):
        open_connection(Database(db))


def test_a_database_that_cannot_be_opened_at_all_is_a_typed_refusal(tmp_path: Path) -> None:
    # A data dir restored as a folder, or on a drive that is no longer mounted, failed OUTSIDE every
    # guard as a raw sqlite3.OperationalError naming neither the path nor a next step — while a
    # byte-corrupted file got a full typed refusal. A refused open is now always typed (R-ARCH-2).
    as_directory = tmp_path / "ghirbal.db"
    as_directory.mkdir()
    with pytest.raises(MigrationError, match="could not open the database"):
        open_connection(Database(as_directory))


@pytest.fixture
def read_only_database(tmp_path: Path) -> Iterator[Path]:
    db = tmp_path / "readonly.db"
    open_connection(Database(db)).close()
    os.chmod(db, stat.S_IREAD)
    yield db
    os.chmod(db, stat.S_IWRITE | stat.S_IREAD)  # or tmp_path cleanup fails on Windows


def test_a_read_only_database_is_refused_before_a_batch_is_wasted(read_only_database: Path) -> None:
    # A read-only file (restored from an archive, copied off read-only media, marked read-only by a
    # sync tool) opens and READS perfectly, because nothing on the open path writes once the schema
    # is current. Ghirbal therefore started, looked healthy, spent the model time on a whole
    # batch, and only discovered at save that nothing could be stored (red-team). Fail at second
    # zero instead, with the one thing the operator needs to know (INV-4).
    with pytest.raises(MigrationError, match="read-only"):
        open_connection(Database(read_only_database))


def test_a_rival_write_lock_during_the_upgrade_is_a_typed_refusal(tmp_path: Path) -> None:
    # The apply stage was the last untyped path in the adapter: a rival holding the write lock past
    # the busy timeout crashed startup with a raw sqlite3.OperationalError("database is locked") and
    # no guidance — one call after _switch_to_wal was hardened for the SAME condition (red-team,
    # two-process). A caller must be able to catch a single MigrationError (R-ARCH-2, R-CODE-3).
    db = tmp_path / "contended.db"
    open_connection(Database(db)).close()
    forge = sqlite3.connect(db)  # roll the recorded version back so an upgrade is genuinely pending
    checksums = "\n".join(M._checksum(m) for m in M._MIGRATIONS[: M.SCHEMA_VERSION - 1])
    forge.execute(
        "UPDATE schema_meta SET version = ?, checksums = ? WHERE id = 0",
        (M.SCHEMA_VERSION - 1, checksums),
    )
    forge.commit()
    forge.close()
    rival = sqlite3.connect(db, isolation_level=None)
    rival.execute("BEGIN IMMEDIATE")
    rival.execute("CREATE TABLE holder (x)")  # a genuine write lock, held across the attempt

    conn = sqlite3.connect(db)
    conn.execute("PRAGMA busy_timeout = 50")  # the real budget is 5 s; the outcome is the same
    with pytest.raises(MigrationError, match="another Ghirbal process"):
        M.apply_migrations(conn)

    conn.close()
    rival.execute("ROLLBACK")
    rival.close()


@pytest.mark.parametrize("forged", ["abc", -1, 3.7])
def test_an_invalid_stored_schema_version_is_a_typed_refusal(
    tmp_path: Path, forged: object
) -> None:
    # SQLite's INTEGER affinity accepts TEXT and REAL here. int(row[0]) then either raised a bare
    # builtins ValueError out of the typed-refusal path, or silently truncated 3.7 -> 3 and planned
    # an upgrade from a version the database never had; a negative version made the checksum loop
    # verify nothing at all and then bricked the DB with a permanent raw "duplicate column name"
    # (red-team). Validate, never coerce (R-DATA-1, INV-9).
    db = tmp_path / f"forged-{forged}.db"
    open_connection(Database(db)).close()
    forge = sqlite3.connect(db)
    forge.execute("UPDATE schema_meta SET version = ? WHERE id = 0", (forged,))
    forge.commit()
    forge.close()

    with pytest.raises(MigrationError, match="invalid schema version"):
        open_connection(Database(db))


def test_ghirbal_tables_with_no_recorded_version_are_refused_not_re_migrated(
    tmp_path: Path,
) -> None:
    # A corrupt schema_meta claiming v0 over a full schema replanned every migration from v1, so the
    # non-idempotent ALTER TABLE ADD COLUMN raised "duplicate column name" on this and every future
    # open, forever, with no guidance. Refuse ONCE, actionably (R-DATA-1).
    db = tmp_path / "zeroed.db"
    open_connection(Database(db)).close()
    forge = sqlite3.connect(db)
    forge.execute("DROP TABLE schema_meta")
    forge.commit()
    forge.close()

    with pytest.raises(MigrationError, match="records no schema version"):
        open_connection(Database(db))
