"""A real SQLite upgrade is checked and backed up before any migration runs (R-DATA-1)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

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
