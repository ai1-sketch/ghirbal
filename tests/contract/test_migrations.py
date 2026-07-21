"""Forward-only migrations must upgrade an EXISTING database, not just build a fresh one (R-DATA-1).

The failure this guards against actually happened once: a schema_meta shape change made older DBs
crash on open with `no such column`. A migration is only correct if a database frozen at version N
opens cleanly at version N+1 with its rows intact.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from ghirbal.adapters.outbound.persistence import migrations as M
from ghirbal.adapters.outbound.persistence.connection import LOCAL_OWNER, open_connection
from ghirbal.adapters.outbound.persistence.rubric_serde import requirements_to_dict
from ghirbal.adapters.outbound.persistence.sqlite_rubric_store import SqliteRubricStore
from ghirbal.application.use_cases.rubric_inputs import must_have_drafts
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.rubric_assembly import assemble_rubric


def _freeze_empty_at_version(db: Path, version: int) -> sqlite3.Connection:
    conn = sqlite3.connect(db)
    for migration in M._MIGRATIONS[:version]:
        conn.executescript(migration)
    conn.execute(
        "CREATE TABLE schema_meta ("
        "  id INTEGER PRIMARY KEY CHECK (id = 0),"
        "  version INTEGER NOT NULL, checksums TEXT NOT NULL DEFAULT ''"
        ")"
    )
    checksums = "\n".join(M._checksum(migration) for migration in M._MIGRATIONS[:version])
    conn.execute(
        "INSERT INTO schema_meta (id, version, checksums) VALUES (0, ?, ?)",
        (version, checksums),
    )
    return conn


def _freeze_at_v2(db: Path) -> None:
    """A database exactly as a shipped install on schema v2 would have it — one approved rubric,
    and NONE of the v3 columns."""
    conn = _freeze_empty_at_version(db, 2)
    conn.execute(
        "INSERT INTO rubrics (version, approved, created_at, payload_json) "
        "VALUES ('oldver', 1, 'now', '[]')"
    )
    conn.commit()
    conn.close()


def _freeze_at_v3(db: Path) -> None:
    _freeze_at_v2(db)
    conn = sqlite3.connect(db)
    conn.executescript(M._MIGRATIONS[2])
    checksums = "\n".join(M._checksum(migration) for migration in M._MIGRATIONS[:3])
    conn.execute("UPDATE schema_meta SET version = 3, checksums = ? WHERE id = 0", (checksums,))
    conn.execute(
        "INSERT INTO scorecards "
        "(id, cv_id, created_at, schema_version, needs_review, coverage_percent, payload_json) "
        "VALUES ('card-1', 'cv-1', 'now', 1, 0, 100.0, '{}')"
    )
    conn.commit()
    conn.close()


def _insert_rubric(
    conn: sqlite3.Connection, schema_version: int, rubric: Rubric, approved: int
) -> None:
    payload = json.dumps(requirements_to_dict(rubric))
    values = (
        rubric.version,
        approved,
        "now",
        payload,
        rubric.jd_context,
        int(rubric.injection_suspected),
    )
    if schema_version == 3:
        conn.execute(
            "INSERT INTO rubrics "
            "(version, approved, created_at, payload_json, jd_context, injection_suspected) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            values,
        )
        return
    conn.execute(
        "INSERT INTO rubrics "
        "(version, approved, created_at, payload_json, jd_context, injection_suspected, owner_key) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (*values, LOCAL_OWNER),
    )


def test_v2_database_upgrades_to_latest_with_rows_intact(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    _freeze_at_v2(db)

    conn = open_connection(db)  # runs apply_migrations

    version = conn.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone()[0]
    assert version == M.SCHEMA_VERSION == 6
    cols = {row[1] for row in conn.execute("PRAGMA table_info(rubrics)")}
    assert {"jd_context", "injection_suspected"} <= cols
    # The pre-existing row survives and defaults to "no JD" — which is what it was scored with.
    row = conn.execute(
        "SELECT approved, jd_context, injection_suspected FROM rubrics WHERE version = 'oldver'"
    ).fetchone()
    assert row == (1, "", 0)
    conn.close()


def test_a_fresh_database_has_the_v4_owner_columns(tmp_path: Path) -> None:
    conn = open_connection(tmp_path / "fresh-v4.db")

    version = conn.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone()[0]
    assert version == M.SCHEMA_VERSION == 6
    assert LOCAL_OWNER == "local"
    table_info = (
        conn.execute("PRAGMA table_info(scorecards)"),
        conn.execute("PRAGMA table_info(rubrics)"),
    )
    for rows in table_info:
        columns = {row[1]: row for row in rows}
        owner = columns["owner_key"]
        assert owner[2:5] == ("TEXT", 1, "'local'")
    conn.close()


@pytest.mark.parametrize("bad_approval", [-1, 2])
def test_v6_approval_check_accepts_only_zero_or_one(tmp_path: Path, bad_approval: int) -> None:
    conn = open_connection(tmp_path / f"approval-{bad_approval}.db")
    insert = (
        "INSERT INTO rubrics "
        "(version, approved, created_at, payload_json, jd_context, injection_suspected, owner_key) "
        "VALUES (?, ?, 'now', '[]', '', 0, ?)"
    )
    conn.execute(insert, ("pending", 0, LOCAL_OWNER))
    conn.execute(insert, ("approved", 1, LOCAL_OWNER))
    conn.commit()

    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        conn.execute(insert, ("corrupt", bad_approval, LOCAL_OWNER))
    assert conn.execute("SELECT approved FROM rubrics ORDER BY version").fetchall() == [(1,), (0,)]
    conn.close()


def test_v6_rejects_a_corrupt_v5_approval_without_modifying_the_database(
    tmp_path: Path,
) -> None:
    db = tmp_path / "corrupt-v5.db"
    conn = _freeze_empty_at_version(db, 5)
    rubric = assemble_rubric(must_have_drafts("python"))
    _insert_rubric(conn, 5, rubric, 2)
    conn.commit()

    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        M.apply_migrations(conn)
    assert conn.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone() == (5,)
    assert conn.execute(
        "SELECT approved FROM rubrics WHERE version = ?", (rubric.version,)
    ).fetchone() == (2,)
    assert (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'rubrics_v6'"
        ).fetchone()
        is None
    )
    conn.close()


def test_v3_rows_are_backfilled_with_the_local_owner(tmp_path: Path) -> None:
    db = tmp_path / "v3.db"
    _freeze_at_v3(db)

    conn = open_connection(db)

    assert conn.execute("SELECT owner_key FROM scorecards WHERE id = 'card-1'").fetchone() == (
        LOCAL_OWNER,
    )
    assert conn.execute("SELECT owner_key FROM rubrics WHERE version = 'oldver'").fetchone() == (
        LOCAL_OWNER,
    )
    conn.close()


@pytest.mark.parametrize("old_version", [3, 4, 5])
def test_legitimate_approval_rows_survive_v3_v4_v5_upgrades(
    tmp_path: Path, old_version: int
) -> None:
    db = tmp_path / f"v{old_version}.db"
    conn = _freeze_empty_at_version(db, old_version)
    pending = assemble_rubric(must_have_drafts("python"))
    approved = assemble_rubric(must_have_drafts("sql"))
    _insert_rubric(conn, old_version, pending, 0)
    _insert_rubric(conn, old_version, approved, 1)
    conn.commit()
    conn.close()

    store = SqliteRubricStore(db)
    pending_after = store.get(pending.version)
    approved_after = store.get(approved.version)
    assert pending_after is not None and pending_after.approved is False
    assert approved_after is not None and approved_after.approved is True
    store.approve(pending.version)
    pending_after = store.get(pending.version)
    assert pending_after is not None and pending_after.approved is True
    assert store._conn.execute("SELECT COUNT(*) FROM rubrics").fetchone() == (2,)
    store.close()


def test_a_fresh_database_stores_the_v3_jd_columns(tmp_path: Path) -> None:
    # A first-ever install runs every migration; a JD rubric must save + read back immediately.
    store = SqliteRubricStore(tmp_path / "fresh.db")
    rubric = assemble_rubric(must_have_drafts("python"), "a job description")
    fetched = store.get(store.save(rubric))
    assert fetched is not None and fetched.jd_context == "a job description"
    store.close()


def test_a_crash_mid_upgrade_rolls_back_so_the_database_is_never_bricked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "ghirbal.db"
    conn = _freeze_empty_at_version(db, 5)
    rubric = assemble_rubric(must_have_drafts("python"))
    _insert_rubric(conn, 5, rubric, 1)
    conn.commit()
    conn.close()

    # Fail after v6 has copied the row and dropped the old table. The enclosing transaction must
    # restore the original v5 table and remove the replacement (R-DATA-1).
    broken_v6 = M._MIGRATIONS[5].replace(
        "ALTER TABLE rubrics_v6 RENAME TO rubrics;",
        "ALTER TABLE missing_table RENAME TO never;\nALTER TABLE rubrics_v6 RENAME TO rubrics;",
    )
    patched = list(M._MIGRATIONS)
    patched[5] = broken_v6
    monkeypatch.setattr(M, "_MIGRATIONS", tuple(patched))
    conn = sqlite3.connect(db)
    with pytest.raises(sqlite3.OperationalError):
        M.apply_migrations(conn)
    conn.close()
    monkeypatch.undo()

    rolled_back = sqlite3.connect(db)
    assert rolled_back.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone() == (5,)
    assert rolled_back.execute("SELECT COUNT(*) FROM rubrics").fetchone() == (1,)
    assert (
        rolled_back.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'rubrics_v6'"
        ).fetchone()
        is None
    )
    rolled_back.close()

    conn = open_connection(db)
    assert conn.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone()[0] == 6
    assert conn.execute(
        "SELECT approved FROM rubrics WHERE version = ?", (rubric.version,)
    ).fetchone() == (1,)
    conn.close()


def test_every_migration_splits_into_runnable_statements() -> None:
    # Enforces the _statements requirement (FIX from red-team): a future migration with a trigger
    # body or a ';' inside a literal would shred into fragments that raise at a user's open. This
    # fails in CI instead, with a precise message, on the exact statement.
    conn = sqlite3.connect(":memory:")
    for migration in M._MIGRATIONS:
        for statement in M._statements(migration):
            conn.execute(statement)
    conn.close()


def test_a_versioned_db_missing_its_checksums_is_refused_not_upgraded_blindly(
    tmp_path: Path,
) -> None:
    # Tamper/corruption guard (R-DATA-1): a row claiming a version but with empty checksums used to
    # SKIP verification entirely (range(min(current, 0)) is empty) and upgrade an unknown schema. It
    # must refuse — an unverifiable base schema is exactly "a DB built by another version".
    db = tmp_path / "forged.db"
    conn = sqlite3.connect(db)
    conn.executescript(M._MIGRATIONS[0])  # a scorecards table of unknown provenance
    conn.execute(
        "CREATE TABLE schema_meta ("
        "  id INTEGER PRIMARY KEY CHECK (id = 0), version INTEGER NOT NULL,"
        "  checksums TEXT NOT NULL DEFAULT '')"
    )
    conn.execute(
        "INSERT INTO schema_meta (id, version, checksums) VALUES (0, ?, '')",
        (M.SCHEMA_VERSION,),
    )  # forged
    conn.commit()
    conn.close()
    with pytest.raises(RuntimeError, match="checksums are missing"):
        open_connection(db)
