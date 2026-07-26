"""Contract suite for the ScorecardRepository port — every adapter must pass it (R-ARCH-4)."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from ghirbal.adapters.outbound.persistence import connection as C
from ghirbal.adapters.outbound.persistence.memory import InMemoryScorecardRepository
from ghirbal.adapters.outbound.persistence.serde import SERDE_SCHEMA_VERSION
from ghirbal.adapters.outbound.persistence.sqlite_repo import SqliteScorecardRepository
from ghirbal.application.ports.repository import ScorecardRepository
from ghirbal.domain.errors import CorruptScorecard, PersistenceError
from ghirbal.domain.scorecard import Provenance, Scorecard, ScoredRequirement
from ghirbal.domain.value_objects import (
    BlockId,
    Coverage,
    CvId,
    RequirementId,
    RubricVersion,
    Verdict,
)


def _sample() -> Scorecard:
    return Scorecard(
        cv_id=CvId("cv1"),
        scored=(
            ScoredRequirement(
                RequirementId("r1"), Verdict.SUPPORTED, (BlockId("B1"),), ("Python for 6 years",)
            ),
            ScoredRequirement(RequirementId("r2"), Verdict.UNASSESSABLE, (), ()),
        ),
        # One assessed requirement, SUPPORTED: 100.0 is the only percent compute_coverage can
        # produce for it, and the read boundary enforces that (INV-2) — a fixture number the code
        # could never compute would be rejected as a tampered row, correctly.
        coverage=Coverage(percent=100.0, assessed=1, unassessable=1, must_have_gap=False),
        provenance=Provenance("fake", "0" * 64, RubricVersion("v1"), "1", "1"),
        needs_review=True,
    )


@pytest.fixture(params=["memory", "sqlite"])
def repo(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[ScorecardRepository]:
    if request.param == "memory":
        yield InMemoryScorecardRepository()  # no lifecycle — close() is not on the port
        return
    sqlite_repo = SqliteScorecardRepository(tmp_path / "ghirbal.db")
    yield sqlite_repo
    sqlite_repo.close()


def test_save_then_get_round_trips(repo: ScorecardRepository) -> None:
    original = _sample()
    scorecard_id = repo.save(original)
    assert repo.get(scorecard_id) == original  # immutable, exact round-trip (R-DATA-2)


def test_sqlite_reads_a_pre_provenance_expansion_payload(tmp_path: Path) -> None:
    repo = SqliteScorecardRepository(tmp_path / "old-scorecard.db")
    original = _sample()
    scorecard_id = repo.save(original)
    row = repo._conn.execute(
        "SELECT schema_version, payload_json FROM scorecards WHERE id = ?", (scorecard_id,)
    ).fetchone()
    assert row is not None
    schema_version, raw = row
    payload = json.loads(raw)
    for field in ("model_quantization", "llama_cpp_build", "extractor", "input_hash"):
        del payload["provenance"][field]
    repo._conn.execute(
        "UPDATE scorecards SET payload_json = ? WHERE id = ?",
        (json.dumps(payload), scorecard_id),
    )
    repo._conn.commit()

    assert schema_version == int(SERDE_SCHEMA_VERSION) == 1
    assert repo.get(scorecard_id) == original


def test_get_missing_returns_none(repo: ScorecardRepository) -> None:
    assert repo.get("does-not-exist") is None


def test_saves_are_independent_ids(repo: ScorecardRepository) -> None:
    id_a = repo.save(_sample())
    id_b = repo.save(_sample())
    assert id_a != id_b  # append-only: each save is a new row


def test_corrupt_payload_fails_closed(tmp_path: Path) -> None:
    repo = SqliteScorecardRepository(tmp_path / "corrupt.db")
    scorecard_id = repo.save(_sample())
    repo._conn.execute(  # white-box: corrupt the stored row on purpose
        'UPDATE scorecards SET payload_json = \'{"cv_id": "x"}\' WHERE id = ?', (scorecard_id,)
    )
    repo._conn.commit()
    with pytest.raises(CorruptScorecard):
        repo.get(scorecard_id)  # a corrupt row is a typed error, never a raw 500 (INV-9)


def test_non_json_payload_fails_closed(tmp_path: Path) -> None:
    # A payload that is not even valid JSON must surface as CorruptScorecard, not a raw
    # JSONDecodeError the app's handler misses -> an uncontrolled 500 (R-CODE-3, INV-9).
    repo = SqliteScorecardRepository(tmp_path / "badjson.db")
    scorecard_id = repo.save(_sample())
    repo._conn.execute(
        "UPDATE scorecards SET payload_json = '{broken' WHERE id = ?", (scorecard_id,)
    )
    repo._conn.commit()
    with pytest.raises(CorruptScorecard):
        repo.get(scorecard_id)


def test_sqlite_save_rolls_back_and_wraps_an_unexpected_sqlite_error(tmp_path: Path) -> None:
    # A storage fault (disk full, locked DB) must cross the port as the typed PersistenceError the
    # sibling rubric store raises, never a raw sqlite3.* exception (R-ARCH-2). And the failed write
    # must ROLL BACK — no half-row, no connection left inside an open write transaction (F059,
    # R-DATA-3). A BEFORE INSERT trigger stands in for the driver fault.
    repo = SqliteScorecardRepository(tmp_path / "failed-save.db")
    repo._conn.executescript(
        "CREATE TRIGGER reject_scorecard BEFORE INSERT ON scorecards "
        "BEGIN SELECT RAISE(ABORT, 'forced persistence failure'); END;"
    )

    with pytest.raises(PersistenceError) as error:
        repo.save(_sample())
    assert isinstance(error.value.__cause__, sqlite3.IntegrityError)
    assert repo._conn.in_transaction is False  # rolled back — no dangling write transaction
    assert repo._conn.execute("SELECT COUNT(*) FROM scorecards").fetchone() == (0,)
    repo.close()


def test_sqlite_get_wraps_an_unexpected_sqlite_error(tmp_path: Path) -> None:
    # A read that hits a storage fault must also surface as PersistenceError, not a raw sqlite leak
    # the /analyze handler would misclassify (R-ARCH-2). Dropping the table stands in for the fault.
    repo = SqliteScorecardRepository(tmp_path / "gone.db")
    scorecard_id = repo.save(_sample())
    repo._conn.execute("DROP TABLE scorecards")

    with pytest.raises(PersistenceError) as error:
        repo.get(scorecard_id)
    assert isinstance(error.value.__cause__, sqlite3.OperationalError)
    repo.close()


def test_unsupported_schema_version_fails_closed(tmp_path: Path) -> None:
    # The schema_version column gates payload semantics; a future/tampered version must fail closed
    # rather than be read under the current rules (R-DATA-2, R-ARCH-9, INV-9).
    repo = SqliteScorecardRepository(tmp_path / "version.db")
    scorecard_id = repo.save(_sample())
    repo._conn.execute("UPDATE scorecards SET schema_version = 999 WHERE id = ?", (scorecard_id,))
    repo._conn.commit()
    with pytest.raises(CorruptScorecard):
        repo.get(scorecard_id)


def test_delete_removes_the_row_and_is_idempotent(repo: ScorecardRepository) -> None:
    # F004/F037: real PII erasure. delete() returns True the first time (a row existed), the record
    # is then gone (get -> None), and a second delete is an idempotent no-op returning False.
    scorecard_id = repo.save(_sample())
    assert repo.delete(scorecard_id) is True
    assert repo.get(scorecard_id) is None
    assert repo.delete(scorecard_id) is False  # already gone -> False, never an error


def test_delete_missing_returns_false(repo: ScorecardRepository) -> None:
    assert repo.delete("does-not-exist") is False


def test_sqlite_delete_wraps_and_rolls_back_an_unexpected_sqlite_error(tmp_path: Path) -> None:
    # A storage fault on delete must cross the port as the typed PersistenceError (R-ARCH-2), and
    # the failed statement must ROLL BACK — no dangling write transaction (R-DATA-3), like save. A
    # BEFORE DELETE trigger stands in for the driver fault.
    repo = SqliteScorecardRepository(tmp_path / "failed-delete.db")
    scorecard_id = repo.save(_sample())
    repo._conn.executescript(
        "CREATE TRIGGER reject_delete BEFORE DELETE ON scorecards "
        "BEGIN SELECT RAISE(ABORT, 'forced delete failure'); END;"
    )

    with pytest.raises(PersistenceError) as error:
        repo.delete(scorecard_id)
    assert isinstance(error.value.__cause__, sqlite3.IntegrityError)
    assert repo._conn.in_transaction is False  # rolled back — no dangling write transaction
    assert repo._conn.execute("SELECT COUNT(*) FROM scorecards").fetchone() == (1,)  # row survived
    repo.close()


def test_delete_erases_the_evidence_bytes_from_every_file_on_disk(tmp_path: Path) -> None:
    # THE erasure contract (R-PII-1, F004/F037). Every existing delete test asserted only LOGICAL
    # absence (get -> None), so nobody noticed that the candidate's verbatim CV quotes stayed
    # byte-recoverable from ghirbal.db forever: SQLite frees a deleted row's pages without zeroing
    # them, and in WAL mode the main file still held the ORIGINAL page until a checkpoint. This
    # looks at the BYTES — the only assertion that can tell "erased" from "hidden".
    marker = "ZZ-CANARY-Fatima-Al-Marri-784199012345678-+971501234567"
    db_path = tmp_path / "erasure.db"
    repo = SqliteScorecardRepository(db_path)
    card = replace(
        _sample(),
        scored=(
            ScoredRequirement(RequirementId("r1"), Verdict.SUPPORTED, (BlockId("B1"),), (marker,)),
            ScoredRequirement(RequirementId("r2"), Verdict.UNASSESSABLE, (), ()),
        ),
    )
    scorecard_id = repo.save(card)
    assert _marker_hits(db_path, marker) > 0  # it really was stored, so absence below means erased

    assert repo.delete(scorecard_id) is True
    assert _marker_hits(db_path, marker) == 0  # gone WHILE the app is still running
    repo.close()
    assert _marker_hits(db_path, marker) == 0  # and gone after a clean shutdown


def test_a_failed_post_commit_scrub_never_relabels_a_completed_delete(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The scrub runs AFTER the DELETE has committed, so its failure cannot un-erase anything. Inside
    # delete()'s exception net it nevertheless turned a completed erasure into PersistenceError —
    # HTTP 500 "scorecard could not be deleted" on the product's one right-to-erasure action, with
    # the operator's retry then answering 404 for a row that was already gone. It is reported and
    # deferred instead, exactly like the BUSY checkpoint one branch over (INV-4, R-PII-1).
    repo = SqliteScorecardRepository(tmp_path / "scrub-fault.db")
    scorecard_id = repo.save(_sample())

    def failing_checkpoint() -> int:
        raise sqlite3.OperationalError("disk I/O error")

    repo._checkpoint_truncate = failing_checkpoint  # type: ignore[method-assign]
    with caplog.at_level("WARNING"):
        assert repo.delete(scorecard_id) is True
    assert "event=erasure_checkpoint_failed" in caplog.text  # never silent (INV-4)
    assert repo._conn.execute("SELECT COUNT(*) FROM scorecards").fetchone() == (0,)
    repo.close()


def test_a_parked_reader_does_not_make_delete_wait_out_the_write_budget(tmp_path: Path) -> None:
    # wal_checkpoint(TRUNCATE) invokes the busy handler, so on the connection's 5 s WRITE budget one
    # parked read snapshot — DB Browser open on ghirbal.db, a backup tool, the sibling rubric
    # store — froze delete() and, through this store's lock, every scorecard read behind it, for
    # 5.5 s (measured) to reach the SAME deferred outcome. The scrub gets its own short budget.
    db_path = tmp_path / "contended.db"
    repo = SqliteScorecardRepository(db_path)
    scorecard_id = repo.save(_sample())
    sibling = sqlite3.connect(db_path, check_same_thread=False)
    sibling.isolation_level = None  # the BEGIN/COMMIT boundary is ours, not the driver's
    sibling.execute("BEGIN")
    sibling.execute("SELECT COUNT(*) FROM scorecards").fetchone()  # snapshot parked until ROLLBACK

    start = time.monotonic()
    assert repo.delete(scorecard_id) is True  # erased regardless — the scrub is deferred, not lost
    elapsed_ms = (time.monotonic() - start) * 1000

    assert elapsed_ms < C._BUSY_TIMEOUT_MS / 2, f"delete blocked for {elapsed_ms:.0f} ms"
    sibling.execute("ROLLBACK")
    sibling.close()
    repo.close()


def _marker_hits(db_path: Path, marker: str) -> int:
    """Occurrences of the marker across the whole database — .db, -wal and -shm are ONE database."""
    needle = marker.encode()
    return sum(
        path.read_bytes().count(needle)
        for path in db_path.parent.iterdir()
        if path.name.startswith(db_path.name)
    )


def test_a_percent_the_stored_verdicts_cannot_reach_fails_closed(tmp_path: Path) -> None:
    # The silent clean pass, through the real read path: percent/100 is a weighted MEAN of the
    # assessed verdicts' points, so a card whose only assessed verdict is UNSUPPORTED can only be
    # 0.0. A row edited to 100% with needs_review cleared used to be SERVED as an authoritative
    # "100% — no gap" for a candidate the tool judged as meeting nothing (INV-2/4/5, INV-9).
    repo = SqliteScorecardRepository(tmp_path / "unreachable.db")
    honest = replace(
        _sample(),
        scored=(ScoredRequirement(RequirementId("r1"), Verdict.UNSUPPORTED, (), ()),),
        coverage=Coverage(percent=0.0, assessed=1, unassessable=0, must_have_gap=True),
        needs_review=True,
    )
    scorecard_id = repo.save(honest)
    payload = json.loads(
        repo._conn.execute(
            "SELECT payload_json FROM scorecards WHERE id = ?", (scorecard_id,)
        ).fetchone()[0]
    )
    payload["coverage"] |= {"percent": 100.0, "must_have_gap": False}
    payload["needs_review"] = False
    repo._conn.execute(
        "UPDATE scorecards SET payload_json = ?, needs_review = 0, coverage_percent = 100.0 "
        "WHERE id = ?",
        (json.dumps(payload), scorecard_id),
    )
    repo._conn.commit()

    with pytest.raises(CorruptScorecard):
        repo.get(scorecard_id)
    repo.close()


def test_promoted_columns_that_disagree_with_the_payload_fail_closed(tmp_path: Path) -> None:
    # needs_review and coverage_percent are written from the SAME card as the payload, so on an
    # honest row they agree by construction — which makes them a free integrity check, and gives
    # those columns their first reader. A payload edited on disk now has to be edited consistently
    # in two places, and a writer bug that let them drift can never be served (INV-9).
    repo = SqliteScorecardRepository(tmp_path / "columns.db")
    scorecard_id = repo.save(_sample())
    repo._conn.execute(
        "UPDATE scorecards SET needs_review = 0 WHERE id = ?", (scorecard_id,)
    )  # the payload still says review
    repo._conn.commit()

    with pytest.raises(CorruptScorecard):
        repo.get(scorecard_id)
    repo.close()


def test_a_lone_surrogate_identifier_crosses_the_port_as_persistence_error(tmp_path: Path) -> None:
    # R-ARCH-2: the port never leaks a library exception. sqlite3 UTF-8-encodes every bound str, and
    # a lone surrogate (legal in a Python str, illegal in UTF-8) raised a raw builtins
    # UnicodeEncodeError — a ValueError, so a `except sqlite3.Error` guard never saw it. The
    # boundary is defined by POSITION, not by one library's exception taxonomy.
    repo = SqliteScorecardRepository(tmp_path / "surrogate.db")
    with pytest.raises(PersistenceError):
        repo.save(replace(_sample(), cv_id=CvId("cv-\ud800")))
    repo.close()


def test_sqlite_delete_is_owner_scoped(tmp_path: Path) -> None:
    # R-ARCH-12: a session can only erase what it owns. Owner B cannot delete owner A's row (returns
    # False, the row stays); owner A then deletes its own row (True). A shared store stays isolated.
    db_path = tmp_path / "owners.db"
    repo_a = SqliteScorecardRepository(db_path, owner_key="owner-a")
    repo_b = SqliteScorecardRepository(db_path, owner_key="owner-b")
    scorecard_id = repo_a.save(_sample())

    assert repo_b.delete(scorecard_id) is False  # not B's row -> no-op
    assert repo_a.get(scorecard_id) is not None  # A's row untouched
    assert repo_a.delete(scorecard_id) is True
    assert repo_a.get(scorecard_id) is None
    repo_a.close()
    repo_b.close()
