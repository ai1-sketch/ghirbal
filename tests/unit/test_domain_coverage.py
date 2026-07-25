"""Domain: coverage is computed in code, fail-closed, unassessable != 0 (INV-2/4/5)."""

from __future__ import annotations

import pytest

from ghirbal.domain.value_objects import (
    _POINTS,
    RequirementCategory,
    RequirementId,
    RequirementResult,
    Verdict,
    compute_coverage,
)


def test_every_assessable_verdict_has_a_points_entry() -> None:
    # NON_CITING_VERDICTS is DERIVED from the enum so a new verdict can't be unrepresentable, but
    # _POINTS is hand-maintained: a future assessable verdict absent from it would enter the
    # denominator and KeyError at compute_coverage. Pin the coverage so that maintenance trap is a
    # clear test failure here, not a cryptic runtime crash (re-audit).
    assessable = {v for v in Verdict if v is not Verdict.UNASSESSABLE}
    missing = assessable - set(_POINTS)
    assert not missing, f"_POINTS must score every assessable verdict; missing {missing}"


def _req(
    verdict: Verdict,
    category: RequirementCategory = RequirementCategory.NICE_TO_HAVE,
    weight: float = 1.0,
) -> RequirementResult:
    return RequirementResult(RequirementId("r"), category, verdict, weight)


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
        RequirementResult(
            RequirementId("r"), RequirementCategory.NICE_TO_HAVE, Verdict.SUPPORTED, -1.0
        )


def test_nan_weight_is_rejected() -> None:
    with pytest.raises(ValueError, match="finite"):
        RequirementResult(
            RequirementId("r"), RequirementCategory.NICE_TO_HAVE, Verdict.SUPPORTED, float("nan")
        )


def test_missing_must_have_is_flagged_not_rejected() -> None:
    cov = compute_coverage([_req(Verdict.UNSUPPORTED, RequirementCategory.MUST_HAVE)])
    assert cov.must_have_gap is True  # flagged for review, never auto-rejected (INV-5)


def test_partial_must_have_is_a_gap() -> None:
    # A partially-met mandatory requirement is NOT met — must reach the human (ADR-0015 KILL fix).
    cov = compute_coverage([_req(Verdict.PARTIAL, RequirementCategory.MUST_HAVE)])
    assert cov.must_have_gap is True


def test_unassessable_must_have_is_a_gap() -> None:
    cov = compute_coverage([_req(Verdict.UNASSESSABLE, RequirementCategory.MUST_HAVE)])
    assert cov.must_have_gap is True  # an unjudgeable mandatory requirement is not confirmed


def test_supported_must_have_is_not_a_gap() -> None:
    cov = compute_coverage([_req(Verdict.SUPPORTED, RequirementCategory.MUST_HAVE)])
    assert cov.must_have_gap is False


def test_partial_nice_to_have_is_not_a_gap() -> None:
    cov = compute_coverage([_req(Verdict.PARTIAL, RequirementCategory.NICE_TO_HAVE)])
    assert cov.must_have_gap is False  # only must-haves are hard gates
