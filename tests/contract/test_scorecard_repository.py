"""Contract suite for the ScorecardRepository port — every adapter must pass it (R-ARCH-4)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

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
        coverage=Coverage(percent=50.0, assessed=1, unassessable=1, must_have_gap=False),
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
