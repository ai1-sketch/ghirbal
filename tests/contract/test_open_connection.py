"""The shared open policy's WAL entry: ride out a racing conversion, refuse typed (R-DATA-1).

The delete->WAL conversion takes an exclusive pager lock that BYPASSES busy_timeout (red-team,
measured: it fails in ~0.4 ms while a normal write on the same connection honors the full 5 s
budget). A simultaneous first open therefore crashed the losing process with a raw untyped
"database is locked" ~25% of the time — before the migration transaction's own race protection
could even engage. ``_switch_to_wal`` closes that gap: bounded retry with the same budget the busy
handler gets, then a typed refusal. Measured post-fix: 12 two-process rounds, 24/24 clean opens.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import cast

import pytest

from ghirbal.adapters.outbound.persistence import connection as C
from ghirbal.adapters.outbound.persistence import migrations as M
from ghirbal.adapters.outbound.persistence.connection import MigrationError, open_connection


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
    open_connection(db).close()  # a real DB: every migration applied, checksums valid
    forged = sqlite3.connect(db)
    forged.execute("UPDATE schema_meta SET version = ? WHERE id = 0", (M.SCHEMA_VERSION + 1,))
    forged.commit()
    forged.close()

    with pytest.raises(MigrationError, match="newer than this build"):
        open_connection(db)

    # The refusal touches nothing: the recorded version is left exactly as forged, not downgraded.
    after = sqlite3.connect(db)
    assert after.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone() == (
        M.SCHEMA_VERSION + 1,
    )
    after.close()
