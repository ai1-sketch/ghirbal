"""Forward-only migrations must upgrade an EXISTING database, not just build a fresh one (R-DATA-1).

The failure this guards against actually happened once: a schema_meta shape change made older DBs
crash on open with `no such column`. A migration is only correct if a database frozen at version N
opens cleanly at version N+1 with its rows intact.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ghirbal.adapters.outbound.persistence import migrations as M
from ghirbal.adapters.outbound.persistence.connection import open_connection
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


def test_v2_database_upgrades_to_v3_with_rows_intact(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    _freeze_at_v2(db)

    conn = open_connection(db)  # runs apply_migrations

    version = conn.execute("SELECT version FROM schema_meta WHERE id = 0").fetchone()[0]
    assert version == M.SCHEMA_VERSION == 3
    cols = {row[1] for row in conn.execute("PRAGMA table_info(rubrics)")}
    assert {"jd_context", "injection_suspected"} <= cols
    # The pre-existing row survives and defaults to "no JD" — which is what it was scored with.
    row = conn.execute(
        "SELECT approved, jd_context, injection_suspected FROM rubrics WHERE version = 'oldver'"
    ).fetchone()
    assert row == (1, "", 0)


def test_a_fresh_database_has_the_v3_columns(tmp_path: Path) -> None:
    # A first-ever install runs every migration; a JD rubric must save + read back immediately.
    store = SqliteRubricStore(tmp_path / "fresh.db")
    rubric = assemble_rubric(must_have_drafts("python"), "a job description")
    fetched = store.get(store.save(rubric))
    assert fetched is not None and fetched.jd_context == "a job description"
