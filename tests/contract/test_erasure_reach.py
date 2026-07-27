"""Logical delete is not erasure — and an erasure may only CLAIM what the bytes show (audit C08).

The shipped byte-grep test already globbed the data directory, so it would have caught this — it
just never created a ``.pre-vN.bak``, so the glob had nothing to find. The tests here enumerate the
whole artifact set instead of one member of it, and they hold the product to the honest half of the
invariant: what a DELETE cannot reach must be REPORTED, never implied away.

What the code can and cannot reach, stated once so no test below has to imply more:

* reached and proven erased — the row, the freed pages (``secure_delete``), the -wal frames (the
  post-commit TRUNCATE checkpoint), and any deferral of that checkpoint (retried at close);
* NOT reached, and therefore reported — the ``.pre-vN.bak`` rollback copies (erasing one would
  destroy the only way back from a failed upgrade) and the OTHER scorecards holding the same CV (the
  port addresses one scorecard id; there is no delete-by-candidate and no list endpoint).
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from ghirbal.adapters.outbound.persistence import connection as C
from ghirbal.adapters.outbound.persistence import migrations as M
from ghirbal.adapters.outbound.persistence.database import Database
from ghirbal.adapters.outbound.persistence.serde import SERDE_SCHEMA_VERSION, scorecard_to_dict
from ghirbal.adapters.outbound.persistence.sqlite_repo import SqliteScorecardRepository
from ghirbal.domain.scorecard import Provenance, Scorecard, ScoredRequirement
from ghirbal.domain.value_objects import (
    BlockId,
    Coverage,
    CvId,
    RequirementId,
    RubricVersion,
    Verdict,
)

MARKER = "ZZ-CANARY-Fatima-Al-Marri-784199012345678-+971501234567"
# What the code says when it cannot reach something. The class test asserts the mapping BOTH ways:
# a surviving artifact must have a line, and a line must have a surviving artifact.
_ROLLBACK_COPIES = "event=erasure_left_rollback_copies"
_SIBLING_ROWS = "event=erasure_left_sibling_rows"


def _card(cv_id: str = "cv1") -> Scorecard:
    return Scorecard(
        cv_id=CvId(cv_id),
        scored=(
            ScoredRequirement(RequirementId("r1"), Verdict.SUPPORTED, (BlockId("B1"),), (MARKER,)),
        ),
        coverage=Coverage(percent=100.0, assessed=1, unassessable=0, must_have_gap=False),
        provenance=Provenance("fake", "0" * 64, RubricVersion("v1"), "1", "1"),
        needs_review=True,
    )


def _hits(path: Path) -> int:
    needle = MARKER.encode()
    return path.read_bytes().count(needle) if path.exists() else 0


def _freeze_at_v5_holding_the_marker(database: Database, scorecard_id: str) -> None:
    """A real pre-upgrade database that already holds the candidate — the audit's case D setup.

    The scorecards table is unchanged between v5 and v6 (v6 rebuilds rubrics), so the row can be
    written with the shape the frozen schema has.
    """
    conn = sqlite3.connect(database.main)
    for migration in M._MIGRATIONS[:-1]:
        conn.executescript(migration)
    conn.execute(
        "CREATE TABLE schema_meta (id INTEGER PRIMARY KEY CHECK (id = 0),"
        " version INTEGER NOT NULL, checksums TEXT NOT NULL DEFAULT '')"
    )
    checksums = "\n".join(M._checksum(m) for m in M._MIGRATIONS[:-1])
    conn.execute(
        "INSERT INTO schema_meta (id, version, checksums) VALUES (0, ?, ?)",
        (M.SCHEMA_VERSION - 1, checksums),
    )
    conn.execute(
        "INSERT INTO scorecards VALUES (?, 'cv1', 'now', ?, 1, 100.0, ?, 'local')",
        (scorecard_id, SERDE_SCHEMA_VERSION, json.dumps(scorecard_to_dict(_card()))),
    )
    conn.commit()
    conn.close()


def test_every_artifact_still_holding_the_evidence_was_reported_as_unreached(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # THE class test. It enumerates the artifact SET — .db, -wal, -shm and every rollback copy — and
    # holds each one to the rule the product's prose must match: a member of the database is ERASED,
    # and anything else that still holds the bytes is NAMED in the erasure report. Before this, the
    # .pre-v6.bak sat beside a "successfully erased" candidate as a live, queryable database holding
    # the payload verbatim, and DELETE /scorecard answered 204 with nothing logged at all.
    database = Database(tmp_path / "ghirbal.db")
    _freeze_at_v5_holding_the_marker(database, "the-only-card")
    repo = SqliteScorecardRepository(database.main)  # the open that writes the .pre-vN.bak
    assert database.backups(), "the upgrade must have produced a rollback copy for this to test"

    with caplog.at_level("WARNING"):
        assert repo.delete("the-only-card") is True
    repo.close()

    members = {path.name for path in database.members() if _hits(path)}
    assert not members, f"the database itself still holds the evidence: {sorted(members)}"
    surviving = {path.name for path in database.backups() if _hits(path)}
    assert (_ROLLBACK_COPIES in caplog.text) == bool(surviving), (
        f"artifacts holding the evidence: {sorted(surviving)}; report: {caplog.text!r}"
    )


def test_other_scorecards_for_the_same_candidate_are_reported_not_implied_away(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Three /analyze runs for one candidate produce three rows; the operator holds one id, and the
    # port can only address that one. The survivors are unreachable (no list endpoint) AND
    # undeletable (no delete-by-candidate) — so the one thing the code CAN do honestly is refuse to
    # let them be silent (INV-4). The count is the only thing logged: never the id (R-PII-1).
    repo = SqliteScorecardRepository(tmp_path / "reruns.db")
    ids = [repo.save(_card()) for _ in range(3)]

    with caplog.at_level("WARNING"):
        assert repo.delete(ids[-1]) is True

    assert f"{_SIBLING_ROWS} count=2" in caplog.text
    assert "cv1" not in caplog.text  # a candidate identifier never reaches the log
    repo.close()


def test_a_complete_erasure_reports_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The other direction, so the report cannot degrade into noise that is always on and therefore
    # says nothing: one row, no rollback copy, nothing left behind — and the log stays quiet.
    repo = SqliteScorecardRepository(tmp_path / "clean.db")
    scorecard_id = repo.save(_card())

    with caplog.at_level("WARNING"):
        assert repo.delete(scorecard_id) is True

    assert _SIBLING_ROWS not in caplog.text and _ROLLBACK_COPIES not in caplog.text
    repo.close()


def test_a_deferred_erasure_is_reported_and_then_finished_by_a_clean_stop(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # A parked external reader (DB Browser, a backup tool, the sibling rubric store) makes the
    # post-commit scrub BUSY, so the zeroed pages stay in the -wal. Measured before the fix: the
    # deferral survived Ghirbal's shutdown too, so the candidate's verbatim quotes sat in
    # ghirbal.db-wal after a "clean" stop while the operator had been told the change was
    # checkpointed into the main file. Two obligations, both asserted: SAY it (INV-4) and FINISH it.
    database = Database(tmp_path / "parked.db")
    repo = SqliteScorecardRepository(database.main)
    scorecard_id = repo.save(_card())
    reader = sqlite3.connect(database.main, check_same_thread=False)
    reader.isolation_level = None
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM scorecards").fetchone()  # snapshot parked

    with caplog.at_level("WARNING"):
        assert repo.delete(scorecard_id) is True
    assert "event=erasure_checkpoint_deferred" in caplog.text  # a deferral is never silent (INV-4)
    assert _hits(database.wal) > 0  # and it really is still there while the reader holds it

    reader.execute("ROLLBACK")
    reader.close()
    repo.close()

    assert _hits(database.wal) == 0 and _hits(database.main) == 0


def test_a_parked_reader_does_not_make_delete_wait_out_the_write_budget(tmp_path: Path) -> None:
    # The scrub's wait is not the write path's: on the connection's 5 s WRITE budget one parked read
    # snapshot froze delete() — and, through this store's lock, every scorecard read behind it — for
    # 5.5 s to reach the SAME deferred outcome it reaches in a quarter second.
    database = Database(tmp_path / "contended.db")
    repo = SqliteScorecardRepository(database.main)
    scorecard_id = repo.save(_card())
    reader = sqlite3.connect(database.main, check_same_thread=False)
    reader.isolation_level = None
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM scorecards").fetchone()

    start = time.monotonic()
    assert repo.delete(scorecard_id) is True
    elapsed_ms = (time.monotonic() - start) * 1000

    assert elapsed_ms < C._BUSY_TIMEOUT_MS / 2, f"delete blocked for {elapsed_ms:.0f} ms"
    # And the SHORT budget must not latch onto the write path: it is read back and restored in a
    # `finally`, so the 250 ms scrub allowance cannot become the connection's permanent one.
    assert repo._conn.execute("PRAGMA busy_timeout").fetchone()[0] == C._BUSY_TIMEOUT_MS
    reader.execute("ROLLBACK")
    reader.close()
    repo.close()


class _CheckpointFails:
    """The real connection, except that ``wal_checkpoint`` raises — a full disk, an I/O error."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def execute(self, sql: str, *args: object) -> sqlite3.Cursor:
        if "wal_checkpoint" in sql:
            raise sqlite3.OperationalError("disk I/O error")
        return self._conn.execute(sql, *args)  # type: ignore[arg-type]


def test_the_write_budget_is_restored_even_when_the_scrub_fails(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The restore lives in a `finally` precisely for this case: without it a FAILED checkpoint would
    # leave the connection on the 250 ms scrub budget for the rest of the session, so every ordinary
    # write contention afterwards becomes a spurious failure on a budget nobody chose.
    repo = SqliteScorecardRepository(tmp_path / "scrub-fails.db")
    repo.save(_card())
    real = repo._conn
    repo._conn = cast(sqlite3.Connection, _CheckpointFails(real))
    with caplog.at_level("WARNING"):
        repo._erase_freed()
    repo._conn = real

    assert "event=erasure_checkpoint_failed" in caplog.text  # reported, never swallowed (INV-4)
    assert real.execute("PRAGMA busy_timeout").fetchone()[0] == C._BUSY_TIMEOUT_MS
    repo.close()


def test_erasure_reaches_every_member_of_the_file_set_and_survives_the_stop(
    tmp_path: Path,
) -> None:
    # The original contract, kept and widened to the SET: the bytes must be gone from ghirbal.db,
    # its -wal and its -shm while the app runs AND after it stops. secure_delete zero-fills the
    # freed page; the TRUNCATE checkpoint is what carries that zeroed page out of the -wal.
    database = Database(tmp_path / "erasure.db")
    repo = SqliteScorecardRepository(database.main)
    scorecard_id = repo.save(replace(_card(), cv_id=CvId("cv-erase")))
    assert sum(_hits(path) for path in database.members()) > 0  # it really was stored

    assert repo.delete(scorecard_id) is True
    assert sum(_hits(path) for path in database.members()) == 0  # gone mid-session
    repo.close()
    assert sum(_hits(path) for path in database.artifacts()) == 0  # and after a clean stop
