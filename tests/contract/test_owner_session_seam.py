"""Owner routing stays adapter-only while SQLite enforces shared-store isolation (R-ARCH-12)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ghirbal.adapters.outbound.persistence.memory import (
    InMemoryRubricStore,
    InMemoryScorecardRepository,
)
from ghirbal.adapters.outbound.persistence.sqlite_repo import SqliteScorecardRepository
from ghirbal.adapters.outbound.persistence.sqlite_rubric_store import SqliteRubricStore
from ghirbal.domain.errors import RubricNotFound
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.rubric_assembly import RequirementDraft, assemble_rubric
from ghirbal.domain.scorecard import Provenance, Scorecard, ScoredRequirement
from ghirbal.domain.value_objects import (
    BlockId,
    Coverage,
    RequirementCategory,
    RubricSource,
    Verdict,
)


def _scorecard() -> Scorecard:
    return Scorecard(
        cv_id="cv1",
        scored=(ScoredRequirement("r1", Verdict.SUPPORTED, (BlockId("B1"),), ("claim",)),),
        coverage=Coverage(percent=100.0, assessed=1, unassessable=0, must_have_gap=False),
        provenance=Provenance("fake", "0" * 64, "v1", "1", "1"),
        needs_review=False,
    )


def _rubric() -> Rubric:
    draft = RequirementDraft("python", RequirementCategory.MUST_HAVE, RubricSource.TYPED)
    return assemble_rubric((draft,), "job description")


def test_scorecard_owner_is_stamped_and_scopes_reads(tmp_path: Path) -> None:
    db_path = tmp_path / "scorecards.db"
    repo_a = SqliteScorecardRepository(db_path, owner_key="owner-a")
    repo_b = SqliteScorecardRepository(db_path, owner_key="owner-b")

    scorecard = _scorecard()
    scorecard_id = repo_a.save(scorecard)

    row = repo_a._conn.execute(
        "SELECT owner_key FROM scorecards WHERE id = ?", (scorecard_id,)
    ).fetchone()
    assert row == ("owner-a",)
    assert repo_b.get(scorecard_id) is None
    assert repo_a.get(scorecard_id) == scorecard
    repo_a.close()
    repo_b.close()


def test_rubric_owner_stamps_and_scopes_get_and_approve(tmp_path: Path) -> None:
    db_path = tmp_path / "rubrics.db"
    store_a = SqliteRubricStore(db_path, owner_key="owner-a")
    store_b = SqliteRubricStore(db_path, owner_key="owner-b")

    rubric = _rubric()
    version = store_a.save(rubric)

    row = store_a._conn.execute(
        "SELECT owner_key FROM rubrics WHERE version = ?", (version,)
    ).fetchone()
    assert row == ("owner-a",)
    assert store_b.get(version) is None
    with pytest.raises(RubricNotFound):
        store_b.approve(version)
    store_a.approve(version)
    fetched = store_a.get(version)
    assert fetched is not None and fetched.approved is True
    store_a.close()
    store_b.close()


def test_memory_fakes_accept_owner_for_constructor_parity() -> None:
    # Two fakes own separate maps, so they cannot prove cross-owner isolation; the shared SQLite
    # integration tests above carry that proof. The parameter keeps adapter constructors swappable.
    repo = InMemoryScorecardRepository(owner_key="owner-a")
    store = InMemoryRubricStore(owner_key="owner-a")

    assert repo.get("missing") is None
    assert store.get("missing") is None
