"""A real SQLite upgrade is checked and backed up before any migration runs (R-DATA-1)."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from ghirbal.adapters.outbound.persistence import connection as C
from ghirbal.adapters.outbound.persistence import migrations as M
from ghirbal.adapters.outbound.persistence.connection import MigrationError, open_connection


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

    conn = open_connection(db_path)
    conn.close()

    backup = sqlite3.connect(_backup_path(db_path))
    assert backup.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone() == (
        M.SCHEMA_VERSION - 1,
    )
    assert backup.execute("SELECT COUNT(*) FROM rubrics").fetchone() == (1,)
    backup.close()


def test_fresh_empty_database_skips_the_preflight_backup(tmp_path: Path) -> None:
    db_path = tmp_path / "fresh.db"

    conn = open_connection(db_path)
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
        open_connection(db_path)
    assert not _backup_path(db_path).exists()


def test_headroom_measures_the_logical_database_not_just_the_main_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The gate whose whole job is "do not start an upgrade that will fill the disk" measured
    # ghirbal.db, while conn.backup copies the LOGICAL database — the main file PLUS everything
    # still sitting in an un-checkpointed -wal. After a crashed overnight batch that is a 4 KB main
    # file, a 50 MB WAL, a 50 MB backup, and a gate demanding 16 MB free (red-team). Here the free
    # space is set to exactly what the OLD formula asked for, and the gate must still refuse.
    db_path = tmp_path / "wal-heavy.db"
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA wal_autocheckpoint = 0")  # a long unattended batch: nothing checkpoints
    conn.execute("CREATE TABLE big (payload TEXT)")
    conn.executemany("INSERT INTO big VALUES (?)", [("x" * 512,) for _ in range(2000)])
    conn.commit()

    main_file = db_path.stat().st_size
    assert main_file < C._logical_size(conn)  # the data is in the -wal; the main file under-reports
    real_usage = shutil.disk_usage(tmp_path)
    old_formula = main_file * 2 + C._BACKUP_MARGIN_BYTES
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: real_usage._replace(free=old_formula))

    with pytest.raises(MigrationError, match="free disk space"):
        C._check_backup_headroom(conn, db_path)
    conn.close()


def test_an_existing_pre_migration_backup_is_never_overwritten(tmp_path: Path) -> None:
    # The .bak is THE rollback artifact every refusal message points at. Two processes that both
    # pre-read the same pending version both wrote it, and the loser — copying AFTER the winner
    # committed — replaced the genuine pre-upgrade copy with a POST-upgrade one, silently, while
    # both reported a clean start (~10% of natural races). Whoever claims the name owns it.
    db_path = tmp_path / "claimed.db"
    _freeze_before_latest(db_path)
    _backup_path(db_path).write_bytes(b"an earlier attempt's copy")

    open_connection(db_path).close()  # upgrades, and must NOT touch the existing backup

    assert _backup_path(db_path).read_bytes() == b"an earlier attempt's copy"


def test_an_empty_backup_claim_left_by_a_crash_is_taken_over_not_honoured(tmp_path: Path) -> None:
    # The flip side of never clobbering: a ZERO-byte .bak is not a backup, it is a claim whose
    # process died before copying anything. Honouring it would migrate with no rollback artifact
    # while a file that looks like one sat beside the database (R-DATA-1).
    db_path = tmp_path / "interrupted.db"
    _freeze_before_latest(db_path)
    _backup_path(db_path).touch()

    open_connection(db_path).close()

    backup = sqlite3.connect(_backup_path(db_path))
    assert backup.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone() == (
        M.SCHEMA_VERSION - 1,
    )
    backup.close()
