"""Forward-only migrations must upgrade an EXISTING database, not just build a fresh one (R-DATA-1).

The failure this guards against actually happened once: a schema_meta shape change made older DBs
crash on open with `no such column`. A migration is only correct if a database frozen at version N
opens cleanly at version N+1 with its rows intact.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from ghirbal.adapters.outbound.persistence import migrations as M
from ghirbal.adapters.outbound.persistence.connection import LOCAL_OWNER, open_connection
from ghirbal.adapters.outbound.persistence.sqlite_rubric_store import SqliteRubricStore
from ghirbal.application.use_cases.rubric_inputs import must_have_drafts
from ghirbal.domain.rubric_assembly import assemble_rubric


def _freeze_at_v2(db: Path) -> None:
    """A database exactly as a shipped install on schema v2 would have it — one approved rubric,
    and NONE of the v3 columns."""
    conn = sqlite3.connect(db)
    conn.executescript(M._MIGRATIONS[0])  # scorecards
    conn.executescript(M._MIGRATIONS[1])  # rubrics, pre-v3 shape
    conn.execute(
        "CREATE TABLE schema_meta ("
        "  id INTEGER PRIMARY KEY CHECK (id = 0),"
        "  version INTEGER NOT NULL, checksums TEXT NOT NULL DEFAULT ''"
        ")"
    )
    checksums = "\n".join(M._checksum(m) for m in M._MIGRATIONS[:2])
    conn.execute("INSERT INTO schema_meta (id, version, checksums) VALUES (0, 2, ?)", (checksums,))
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


def test_v2_database_upgrades_to_latest_with_rows_intact(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    _freeze_at_v2(db)

    conn = open_connection(db)  # runs apply_migrations

    version = conn.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone()[0]
    assert version == M.SCHEMA_VERSION == 5
    cols = {row[1] for row in conn.execute("PRAGMA table_info(rubrics)")}
    assert {"jd_context", "injection_suspected"} <= cols
    # The pre-existing row survives and defaults to "no JD" — which is what it was scored with.
    row = conn.execute(
        "SELECT approved, jd_context, injection_suspected FROM rubrics WHERE version = 'oldver'"
    ).fetchone()
    assert row == (1, "", 0)


def test_a_fresh_database_has_the_v4_owner_columns(tmp_path: Path) -> None:
    conn = open_connection(tmp_path / "fresh-v4.db")

    version = conn.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone()[0]
    assert version == M.SCHEMA_VERSION == 5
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


def test_a_fresh_database_stores_the_v3_jd_columns(tmp_path: Path) -> None:
    # A first-ever install runs every migration; a JD rubric must save + read back immediately.
    store = SqliteRubricStore(tmp_path / "fresh.db")
    rubric = assemble_rubric(must_have_drafts("python"), "a job description")
    fetched = store.get(store.save(rubric))
    assert fetched is not None and fetched.jd_context == "a job description"


def test_a_crash_mid_upgrade_rolls_back_so_the_database_is_never_bricked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The data-loss bug this closes. The old apply used executescript, which COMMITs each migration
    # before the version bump — so a crash between the two (a dead process, a full disk) left the v3
    # columns durably added while schema_meta still said v2. The next open re-ran v3, hit a
    # non-idempotent ADD COLUMN -> "duplicate column" forever, and permanently BRICKED a database
    # holding real scorecards. The fix runs the whole upgrade + the bump in ONE transaction.
    db = tmp_path / "ghirbal.db"
    _freeze_at_v2(db)  # a shipped v2 install, with one approved rubric row = real data

    # Simulate the crash: a v3 that adds the real columns and then hits a failing statement.
    broken_v3 = M._MIGRATIONS[2] + "\nALTER TABLE rubrics ADD COLUMN jd_context TEXT;"
    patched = list(M._MIGRATIONS)  # length-robust: keeps v4/v5 so SCHEMA_VERSION still matches
    patched[2] = broken_v3
    monkeypatch.setattr(M, "_MIGRATIONS", tuple(patched))
    conn = sqlite3.connect(db)
    with pytest.raises(sqlite3.OperationalError):
        M.apply_migrations(conn)
    conn.close()
    monkeypatch.undo()

    # The promise: the half-applied v3 was rolled back, so the DB is still a clean v2 with its row
    # intact — and a normal open now applies v3 cleanly instead of bricking on "duplicate column".
    conn = open_connection(db)
    columns = {r[1] for r in conn.execute("PRAGMA table_info(rubrics)")}
    assert {"jd_context", "injection_suspected"} <= columns
    assert conn.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone()[0] == 5
    assert conn.execute("SELECT COUNT(*) FROM rubrics WHERE version = 'oldver'").fetchone()[0] == 1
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
