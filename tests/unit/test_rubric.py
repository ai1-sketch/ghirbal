"""A rubric with duplicate requirement ids is rejected at construction (INV-8)."""

from __future__ import annotations

import pytest

from ghirbal.domain.errors import DuplicateRequirementIds
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import RequirementCategory


def test_duplicate_requirement_ids_rejected() -> None:
    with pytest.raises(DuplicateRequirementIds):
        Rubric(
            requirements=(
                Requirement("r1", "python", RequirementCategory.MUST_HAVE),
                Requirement("r1", "sql", RequirementCategory.MUST_HAVE),
            ),
            version="v1",
            approved=True,
        )


def test_unique_requirement_ids_accepted() -> None:
    rubric = Rubric(
        requirements=(
            Requirement("r1", "python", RequirementCategory.MUST_HAVE),
            Requirement("r2", "sql", RequirementCategory.NICE_TO_HAVE),
        ),
        version="v1",
        approved=True,
    )
    assert len(rubric.requirements) == 2
