"""Contract suite for the ScorecardRepository port — every adapter must pass it (R-ARCH-4)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ghirbal.adapters.outbound.persistence.memory import InMemoryScorecardRepository
from ghirbal.adapters.outbound.persistence.sqlite_repo import SqliteScorecardRepository
from ghirbal.application.ports.repository import ScorecardRepository
from ghirbal.domain.scorecard import Provenance, Scorecard, ScoredRequirement
from ghirbal.domain.value_objects import BlockId, Coverage, Verdict


def _sample() -> Scorecard:
    return Scorecard(
        cv_id="cv1",
        scored=(
            ScoredRequirement("r1", Verdict.SUPPORTED, (BlockId("B1"),)),
            ScoredRequirement("r2", Verdict.UNASSESSABLE, ()),
        ),
        coverage=Coverage(percent=50.0, assessed=1, unassessable=1, must_have_gap=False),
        provenance=Provenance("fake", "0" * 64, "v1", "1", "1"),
        needs_review=True,
    )


@pytest.fixture(params=["memory", "sqlite"])
def repo(request: pytest.FixtureRequest, tmp_path: Path) -> ScorecardRepository:
    if request.param == "memory":
        return InMemoryScorecardRepository()
    return SqliteScorecardRepository(tmp_path / "ghirbal.db")


def test_save_then_get_round_trips(repo: ScorecardRepository) -> None:
    original = _sample()
    scorecard_id = repo.save(original)
    assert repo.get(scorecard_id) == original  # immutable, exact round-trip (R-DATA-2)


def test_get_missing_returns_none(repo: ScorecardRepository) -> None:
    assert repo.get("does-not-exist") is None


def test_saves_are_independent_ids(repo: ScorecardRepository) -> None:
    id_a = repo.save(_sample())
    id_b = repo.save(_sample())
    assert id_a != id_b  # append-only: each save is a new row
