"""The human-approved, versioned rubric a CV is scored against (INV-8)."""

from __future__ import annotations

from dataclasses import dataclass

from ghirbal.domain.errors import DuplicateRequirementIds
from ghirbal.domain.value_objects import RequirementCategory, RubricSource


@dataclass(frozen=True)
class Requirement:
    id: str
    text: str
    category: RequirementCategory
    weight: float = 1.0
    source: RubricSource = RubricSource.TYPED  # provenance for the gate; scoring ignores it


@dataclass(frozen=True)
class Rubric:
    requirements: tuple[Requirement, ...]
    version: str
    approved: bool = False  # scoring refuses to run until a human approves (INV-8)
    # The job description, carried as CONTEXT for judging (ADR-0022): it is NOT a source of
    # requirements — the human writes those — it only tells the model what the role means, so
    # "experience with APIs" is read as software, not petroleum API standards. Part of `version`,
    # so one version always means one set of scoring inputs (INV-6).
    jd_context: str = ""
    # The JD itself tried to instruct the model. It is untrusted text like any CV (INV-9), and it
    # reaches EVERY CV in the batch — so the flag rides with the rubric to every scorecard.
    injection_suspected: bool = False

    def __post_init__(self) -> None:
        ids = [r.id for r in self.requirements]
        if len(ids) != len(set(ids)):
            # A duplicate id means the human-approved SET is ambiguous — reject it
            # rather than silently double-count the requirement (INV-8, R-ARCH-8).
            raise DuplicateRequirementIds(f"duplicate requirement ids in rubric {self.version!r}")
