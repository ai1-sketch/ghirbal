"""A rubric with duplicate requirement ids is rejected at construction (INV-8)."""

from __future__ import annotations

import pytest

from ghirbal.domain.errors import DuplicateRequirementIds
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import RequirementCategory, RequirementId, RubricVersion


def test_duplicate_requirement_ids_rejected() -> None:
    with pytest.raises(DuplicateRequirementIds):
        Rubric(
            requirements=(
                Requirement(RequirementId("r1"), "python", RequirementCategory.MUST_HAVE),
                Requirement(RequirementId("r1"), "sql", RequirementCategory.MUST_HAVE),
            ),
            version=RubricVersion("v1"),
            approved=True,
        )


def test_unique_requirement_ids_accepted() -> None:
    rubric = Rubric(
        requirements=(
            Requirement(RequirementId("r1"), "python", RequirementCategory.MUST_HAVE),
            Requirement(RequirementId("r2"), "sql", RequirementCategory.NICE_TO_HAVE),
        ),
        version=RubricVersion("v1"),
        approved=True,
    )
    assert len(rubric.requirements) == 2


@pytest.mark.parametrize("bad", [-1.0, float("nan"), float("inf")])
def test_requirement_rejects_a_non_finite_or_negative_weight(bad: float) -> None:
    # The weight invariant lives in the owning type: a NaN/inf/negative weight is unconstructible,
    # not a scoring-time surprise (R-CODE-2, INV-4). NaN must not slip past a bare `< 0` check.
    with pytest.raises(ValueError, match="finite, non-negative"):
        Requirement(RequirementId("R1"), "python", RequirementCategory.MUST_HAVE, bad)


def test_requirement_accepts_a_finite_non_negative_weight() -> None:
    assert (
        Requirement(RequirementId("R1"), "python", RequirementCategory.MUST_HAVE, 2.5).weight == 2.5
    )
