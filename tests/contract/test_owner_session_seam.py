"""Owner routing stays adapter-only while SQLite enforces shared-store isolation (R-ARCH-12)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ghirbal.adapters.outbound.persistence.sqlite_repo import SqliteScorecardRepository
from ghirbal.adapters.outbound.persistence.sqlite_rubric_store import SqliteRubricStore
from ghirbal.domain.errors import RubricNotFound
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.rubric_assembly import RequirementDraft, assemble_rubric
from ghirbal.domain.scorecard import Provenance, Scorecard, ScoredRequirement
from ghirbal.domain.value_objects import (
    BlockId,
    Coverage,
    CvId,
    RequirementCategory,
    RequirementId,
    RubricSource,
    RubricVersion,
    Verdict,
)


def _scorecard() -> Scorecard:
    return Scorecard(
        cv_id=CvId("cv1"),
        scored=(
            ScoredRequirement(RequirementId("r1"), Verdict.SUPPORTED, (BlockId("B1"),), ("claim",)),
        ),
        coverage=Coverage(percent=100.0, assessed=1, unassessable=0, must_have_gap=False),
        provenance=Provenance("fake", "0" * 64, RubricVersion("v1"), "1", "1"),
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


def test_two_owners_saving_identical_rubric_content_stay_isolated(tmp_path: Path) -> None:
    # The content-hash `version` collides across owners. Before the v5 composite PK, owner B's save
    # was silently dropped (INSERT OR IGNORE) and B could then neither get nor approve it (Codex +
    # correctness red-team). Now each owner owns its own approval row for the same content (INV-8).
    db_path = tmp_path / "rubrics.db"
    store_a = SqliteRubricStore(db_path, owner_key="owner-a")
    store_b = SqliteRubricStore(db_path, owner_key="owner-b")
    rubric = _rubric()

    version = store_a.save(rubric)
    assert store_b.save(rubric) == version  # identical content -> identical version, own row

    store_a.approve(version)
    # B's row is independent: it exists for B, is NOT auto-approved by A, and B can approve it.
    b_before = store_b.get(version)
    assert b_before is not None and b_before.approved is False
    store_b.approve(version)
    b_after = store_b.get(version)
    assert b_after is not None and b_after.approved is True
    a_still = store_a.get(version)  # A's approval is unaffected
    assert a_still is not None and a_still.approved is True
    store_a.close()
    store_b.close()
