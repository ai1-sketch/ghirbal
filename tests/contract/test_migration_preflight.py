"""A real SQLite upgrade is checked and backed up before any migration runs (R-DATA-1)."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from ghirbal.adapters.outbound.persistence import connection as C
from ghirbal.adapters.outbound.persistence import migrations as M
from ghirbal.adapters.outbound.persistence.connection import MigrationError, open_connection
from ghirbal.adapters.outbound.persistence.database import Database


def _freeze_before_latest(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    for migration in M._MIGRATIONS[:-1]:
        conn.executescript(migration)
    conn.execute(
        "CREATE TABLE schema_meta ("
        "  id INTEGER PRIMARY KEY CHECK (id = 0),"
        "  version INTEGER NOT NULL, checksums TEXT NOT NULL DEFAULT ''"
        ")"
    )
    checksums = "\n".join(M._checksum(migration) for migration in M._MIGRATIONS[:-1])
    conn.execute(
        "INSERT INTO schema_meta (id, version, checksums) VALUES (0, ?, ?)",
        (M.SCHEMA_VERSION - 1, checksums),
    )
    conn.execute(
        "INSERT INTO rubrics (version, approved, created_at, payload_json) "
        "VALUES ('oldver', 1, 'now', '[]')"
    )
    conn.commit()
    conn.close()


def _backup_path(db_path: Path) -> Path:
    return db_path.with_name(f"{db_path.name}.pre-v{M.SCHEMA_VERSION}.bak")


def test_real_upgrade_creates_a_consistent_pre_migration_backup(tmp_path: Path) -> None:
    db_path = tmp_path / "old.db"
    _freeze_before_latest(db_path)

    conn = open_connection(Database(db_path))
    conn.close()

    backup = sqlite3.connect(_backup_path(db_path))
    assert backup.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone() == (
        M.SCHEMA_VERSION - 1,
    )
    assert backup.execute("SELECT COUNT(*) FROM rubrics").fetchone() == (1,)
    backup.close()


def test_fresh_empty_database_skips_the_preflight_backup(tmp_path: Path) -> None:
    db_path = tmp_path / "fresh.db"

    conn = open_connection(Database(db_path))
    conn.close()

    assert not _backup_path(db_path).exists()


def test_corrupt_database_refuses_to_migrate(tmp_path: Path) -> None:
    db_path = tmp_path / "corrupt.db"
    _freeze_before_latest(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA writable_schema = ON")
    conn.execute("UPDATE sqlite_master SET rootpage = 999999 WHERE name = 'rubrics'")
    conn.execute("PRAGMA writable_schema = OFF")
    conn.commit()
    conn.close()

    with pytest.raises(MigrationError, match="preflight failed"):
        open_connection(Database(db_path))
    assert not _backup_path(db_path).exists()


def _wal_heavy(tmp_path: Path, name: str) -> tuple[sqlite3.Connection, Database]:
    """A database whose bytes are almost all in an un-checkpointed -wal — a crashed overnight batch.

    Measured shape after such a crash: a 4 KB main file, a 50 MB WAL, a 50 MB backup to come, and a
    headroom gate demanding 16 MB free (red-team).
    """
    database = Database(tmp_path / name)
    conn = sqlite3.connect(database.main)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA wal_autocheckpoint = 0")  # a long unattended batch: nothing checkpoints
    conn.execute("CREATE TABLE big (payload TEXT)")
    conn.executemany("INSERT INTO big VALUES (?)", [("x" * 512,) for _ in range(2000)])
    conn.commit()
    return conn, database


def test_headroom_measures_the_logical_database_not_just_the_main_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # HALF ONE of the headroom fix, pinned alone: WHAT is measured. conn.backup copies the LOGICAL
    # database — the main file PLUS everything still in an un-checkpointed -wal — so measuring
    # ghirbal.db under-counts without bound. Free space is set to exactly what the main file alone
    # would justify at the CURRENT factor, so only the switch to the logical size can refuse here;
    # reverting _logical_size to db_path.stat().st_size makes this test, and only this test, fail.
    conn, database = _wal_heavy(tmp_path, "wal-heavy.db")
    main_file = database.main.stat().st_size
    assert main_file < C._logical_size(conn)  # the data is in the -wal; the main file under-reports
    real_usage = shutil.disk_usage(tmp_path)
    main_file_only = main_file * C._UPGRADE_SIZE_FACTOR + C._BACKUP_MARGIN_BYTES
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: real_usage._replace(free=main_file_only))

    with pytest.raises(MigrationError, match="free disk space"):
        C._check_backup_headroom(conn, database)
    conn.close()


def test_headroom_budgets_three_copies_of_the_database_not_two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # HALF TWO: HOW MUCH. An upgrade needs THREE times the database on disk — the .pre-vN.bak, the
    # rebuilt tables a v5/v6-shaped migration creates beside the originals, and the WAL frames
    # holding those new pages until the one migration transaction commits. Budgeting only
    # backup+rebuild under-counted the measured peak by 1.47x on a 410 MB database, so the gate
    # passed and the upgrade died mid-rebuild on the exact full disk it exists to prevent. Free
    # space is set to exactly what a 2x budget would have accepted; a 3x budget must still refuse.
    conn, database = _wal_heavy(tmp_path, "three-copies.db")
    logical = C._logical_size(conn)
    real_usage = shutil.disk_usage(tmp_path)
    two_copies = logical * 2 + C._BACKUP_MARGIN_BYTES
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: real_usage._replace(free=two_copies))

    with pytest.raises(MigrationError, match="free disk space"):
        C._check_backup_headroom(conn, database)

    # And the gate is not simply always-refuse: one byte more than three copies need is accepted.
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _p: real_usage._replace(free=logical * 3 + C._BACKUP_MARGIN_BYTES),
    )
    C._check_backup_headroom(conn, database)
    conn.close()


def test_an_existing_pre_migration_backup_is_never_overwritten(tmp_path: Path) -> None:
    # The .bak is THE rollback artifact every refusal message points at. Two processes that both
    # pre-read the same pending version both wrote it, and the loser — copying AFTER the winner
    # committed — replaced the genuine pre-upgrade copy with a POST-upgrade one, silently, while
    # both reported a clean start (~10% of natural races). Whoever claims the name owns it.
    database = Database(tmp_path / "claimed.db")
    _freeze_before_latest(database.main)
    _backup_path(database.main).write_bytes(b"an earlier attempt's copy")

    open_connection(database).close()  # upgrades, and must NOT touch the existing file

    assert _backup_path(database.main).read_bytes() == b"an earlier attempt's copy"
    # ...and, because that file proves nothing about THIS database, the upgrade must still have
    # taken a rollback copy of its own rather than migrating with none (audit C17).
    assert _a_real_rollback_copy_of(database) is not None


def _a_real_rollback_copy_of(database: Database) -> Path | None:
    """The rollback artifact that is genuinely a pre-upgrade copy of this database, if any."""
    for candidate in database.backups():
        try:
            copy = sqlite3.connect(candidate)
            version = copy.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone()
            copy.close()
        except sqlite3.Error:
            continue
        if version == (M.SCHEMA_VERSION - 1,):
            return candidate
    return None


def test_a_stale_backup_left_beside_a_different_database_is_not_mistaken_for_its_own(
    tmp_path: Path,
) -> None:
    # The function's own docstring used to assert this could not happen: "an EXISTING .bak can only
    # be a pre-vN copy, because a database already at vN returns from the preflight long before this
    # runs." True of one database; the artifact set is not scoped to one. Upgrade database A (which
    # writes the genuine .pre-vN.bak), then restore a DIFFERENT database at the old version beside
    # that stale artifact — the shape of "I restored last quarter's data". The old rule skipped the
    # backup entirely, so B migrated with NO rollback artifact while a file that looked exactly like
    # one, holding A's candidates, sat next to it — and every refusal message points there.
    database = Database(tmp_path / "ghirbal.db")
    _freeze_before_latest(database.main)
    open_connection(database).close()  # upgrade #1: writes the genuine copy of database A
    stale = _backup_path(database.main)
    assert stale.exists()
    a_bytes = stale.read_bytes()

    database.main.unlink()  # months later: a different database restored under the same name
    for sibling in (database.wal, database.shm):
        sibling.unlink(missing_ok=True)
    _freeze_before_latest(database.main)
    open_connection(database).close()  # upgrade #2

    assert stale.read_bytes() == a_bytes, "the stale artifact was clobbered"
    copy = _a_real_rollback_copy_of(database)
    assert copy is not None and copy != stale, "upgrade #2 migrated with no rollback copy"


def test_the_upgrade_refuses_rather_than_migrate_with_nowhere_left_to_put_a_rollback_copy(
    tmp_path: Path,
) -> None:
    # The disambiguation is BOUNDED on purpose: answering "the folder is full of artifacts nobody
    # owns" by quietly adding one more, forever, is not a fix. Past the bound the operator is told
    # what to move aside — which is also the first thing in the product that ENUMERATES the .bak
    # files it has written (audit C08: nothing listed, aged or removed them).
    database = Database(tmp_path / "crowded.db")
    _freeze_before_latest(database.main)
    for attempt in range(C._MAX_BACKUP_CLAIMS):
        database.backup_for(M.SCHEMA_VERSION, attempt).write_bytes(b"not this database's copy")

    with pytest.raises(MigrationError, match="rollback artifacts"):
        open_connection(database)


def test_an_empty_backup_claim_left_by_a_crash_is_taken_over_not_honoured(tmp_path: Path) -> None:
    # The flip side of never clobbering: a ZERO-byte .bak is not a backup, it is a claim whose
    # process died before copying anything. Honouring it would migrate with no rollback artifact
    # while a file that looks like one sat beside the database (R-DATA-1).
    db_path = tmp_path / "interrupted.db"
    _freeze_before_latest(db_path)
    _backup_path(db_path).touch()

    open_connection(Database(db_path)).close()

    backup = sqlite3.connect(_backup_path(db_path))
    assert backup.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone() == (
        M.SCHEMA_VERSION - 1,
    )
    backup.close()
