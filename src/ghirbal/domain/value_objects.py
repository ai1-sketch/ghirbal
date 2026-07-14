"""Pure domain value objects and the coverage computation (INV-2, INV-4, INV-5)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import NewType

BlockId = NewType("BlockId", str)


class Verdict(Enum):
    """How a single job requirement is judged against a CV (ADR-0004)."""

    SUPPORTED = "supported"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"
    CONTRADICTED = "contradicted"
    UNASSESSABLE = "unassessable"


class RequirementCategory(Enum):
    MUST_HAVE = "must_have"
    NICE_TO_HAVE = "nice_to_have"


class RubricSource(Enum):
    """Where a requirement came from (ADR-0015). Shown at the approval gate; scoring ignores it."""

    TYPED = "typed"  # human-authored — authorship counts as approval (INV-8)
    JD_EXTRACTED = "jd_extracted"  # model-proposed from a JD — the human must approve it


# Points each verdict contributes. UNASSESSABLE is intentionally absent: it is
# excluded from the denominator entirely, never treated as zero (INV-4).
_POINTS: dict[Verdict, float] = {
    Verdict.SUPPORTED: 1.0,
    Verdict.PARTIAL: 0.5,
    Verdict.UNSUPPORTED: 0.0,
    Verdict.CONTRADICTED: 0.0,
}


@dataclass(frozen=True)
class RequirementResult:
    requirement_id: str
    category: RequirementCategory
    verdict: Verdict
    weight: float = 1.0

    def __post_init__(self) -> None:
        # Make illegal states unrepresentable at the boundary (R-CODE-2). A NaN
        # weight would otherwise slip past a `< 0` check and poison coverage (INV-4).
        if not math.isfinite(self.weight) or self.weight < 0:
            raise ValueError(f"weight must be a finite, non-negative number, got {self.weight}")


@dataclass(frozen=True)
class Coverage:
    """Computed-in-code coverage — never emitted by the model (INV-2)."""

    percent: float | None  # None when nothing was assessable (fail-closed, INV-4)
    assessed: int
    unassessable: int
    must_have_gap: bool


def compute_coverage(results: list[RequirementResult]) -> Coverage:
    """Aggregate per-requirement verdicts into a coverage figure, in code.

    UNASSESSABLE requirements are excluded from the score (INV-4). If nothing is
    assessable — or the assessable weights sum to zero — ``percent`` is ``None``
    (fail-closed, never a silent zero or a crash). A missing MUST_HAVE is flagged,
    never auto-rejected (INV-5).
    """
    assessable = [r for r in results if r.verdict is not Verdict.UNASSESSABLE]
    unassessable = len(results) - len(assessable)
    # A hard gate that is not CLEARLY met is a gap: anything other than SUPPORTED on a must-have
    # (incl. PARTIAL and UNASSESSABLE) must reach the human — a partly-met mandatory requirement
    # is not met, an unjudgeable one is not confirmed (ADR-0015; was silently passing on PARTIAL).
    must_have_gap = any(
        r.category is RequirementCategory.MUST_HAVE and r.verdict is not Verdict.SUPPORTED
        for r in results
    )

    total = sum(r.weight for r in assessable)
    if not assessable or total <= 0:
        return Coverage(None, len(assessable), unassessable, must_have_gap)

    earned = sum(_POINTS[r.verdict] * r.weight for r in assessable)
    percent = round(100.0 * earned / total, 1)
    return Coverage(percent, len(assessable), unassessable, must_have_gap)
