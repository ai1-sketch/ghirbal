"""Domain: coverage is computed in code, fail-closed, unassessable != 0 (INV-2/4/5)."""

from __future__ import annotations

import pytest

from ghirbal.domain.value_objects import (
    RequirementCategory,
    RequirementResult,
    Verdict,
    compute_coverage,
)


def _req(
    verdict: Verdict,
    category: RequirementCategory = RequirementCategory.NICE_TO_HAVE,
    weight: float = 1.0,
) -> RequirementResult:
    return RequirementResult("r", category, verdict, weight)


def test_full_coverage() -> None:
    assert compute_coverage([_req(Verdict.SUPPORTED), _req(Verdict.SUPPORTED)]).percent == 100.0


def test_partial_counts_as_half() -> None:
    assert compute_coverage([_req(Verdict.SUPPORTED), _req(Verdict.PARTIAL)]).percent == 75.0


def test_unassessable_is_excluded_not_zeroed() -> None:
    cov = compute_coverage([_req(Verdict.SUPPORTED), _req(Verdict.UNASSESSABLE)])
    assert cov.percent == 100.0  # excluded from the denominator, not counted as 0
    assert cov.unassessable == 1


def test_fail_closed_when_nothing_assessable() -> None:
    cov = compute_coverage([_req(Verdict.UNASSESSABLE), _req(Verdict.UNASSESSABLE)])
    assert cov.percent is None  # never a silent zero (INV-4)


def test_fail_closed_when_all_weights_zero() -> None:
    cov = compute_coverage([_req(Verdict.SUPPORTED, weight=0.0)])
    assert cov.percent is None  # no ZeroDivisionError — fail closed (INV-4)


def test_negative_weight_is_rejected() -> None:
    with pytest.raises(ValueError, match="non-negative"):
        RequirementResult("r", RequirementCategory.NICE_TO_HAVE, Verdict.SUPPORTED, -1.0)


def test_nan_weight_is_rejected() -> None:
    with pytest.raises(ValueError, match="finite"):
        RequirementResult("r", RequirementCategory.NICE_TO_HAVE, Verdict.SUPPORTED, float("nan"))


def test_missing_must_have_is_flagged_not_rejected() -> None:
    cov = compute_coverage([_req(Verdict.UNSUPPORTED, RequirementCategory.MUST_HAVE)])
    assert cov.must_have_gap is True  # flagged for review, never auto-rejected (INV-5)
