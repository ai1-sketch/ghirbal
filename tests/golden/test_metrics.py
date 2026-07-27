"""Unit tests for the golden-eval metrics (no model needed — runs in the normal suite)."""

from __future__ import annotations

import pytest

from .metrics import AnchorObservation, anchor_precision, score


def test_all_exact_matches_are_full_accuracy() -> None:
    m = score([("supported", "supported"), ("unsupported", "unsupported")])
    assert m.verdict_accuracy == 1.0 and m.decision_accuracy == 1.0 and m.unassessable_rate == 0.0


def test_decision_accuracy_forgives_not_supported_variants() -> None:
    # A gap the model calls `unassessable` instead of `unsupported` is still the right DECISION
    # (not-supported -> must-have-gap), even though the exact verdict differs.
    m = score([("unsupported", "unassessable")])
    assert m.decision_accuracy == 1.0  # both are "not supported"
    assert m.verdict_accuracy == 0.0  # but not an exact match
    assert m.unassessable_rate == 1.0


def test_a_missed_support_is_a_decision_error() -> None:
    # Predicting not-supported when the truth is supported flips the recruiter's decision.
    m = score([("supported", "unsupported")])
    assert m.decision_accuracy == 0.0 and m.verdict_accuracy == 0.0


def test_confusion_counts_pairs() -> None:
    m = score([("supported", "supported"), ("supported", "partial"), ("supported", "supported")])
    assert m.confusion[("supported", "supported")] == 2
    assert m.confusion[("supported", "partial")] == 1


def test_false_supported_is_the_harmful_direction_only() -> None:
    # Predicting `supported` when the truth is NOT supported is the harmful error (a gap sold as a
    # match — the ADR-0022 founder bug). The reverse (a real support missed) is a different error
    # and must NOT count here. It gets its own metric so it can be hard-gated at zero.
    m = score(
        [
            ("unsupported", "supported"),  # false supported (harmful)
            ("supported", "unsupported"),  # missed support — NOT a false-supported
            ("supported", "supported"),  # correct
        ]
    )
    assert m.false_supported == 1
    assert m.false_supported_rate == pytest.approx(1 / 3)


def test_empty_is_zero_not_a_crash() -> None:
    m = score([])
    assert m.total == 0 and m.decision_accuracy == 0.0 and m.unassessable_rate == 0.0
    assert m.false_supported == 0 and m.false_supported_rate == 0.0


# --- anchor precision (F067): the block cited for a supported/partial verdict must be the RIGHT one


def test_anchor_precision_all_correct_is_full_and_no_misanchors() -> None:
    m = anchor_precision(
        [
            AnchorObservation("R1", ("B2",), frozenset({"B2"})),
            AnchorObservation("R2", ("B3",), frozenset({"B3"})),
        ]
    )
    assert m.precision == 1.0 and m.claims == 2 and m.clean == 2
    assert m.misanchored == ()


def test_anchor_precision_catches_the_founder_name_block_bug() -> None:
    # The exact ADR-0022 failure: a supported verdict anchored to the candidate's NAME block (B1),
    # a real, valid, but IRRELEVANT anchor for a Python requirement genuinely supported by B2.
    m = anchor_precision([AnchorObservation("R1", ("B1",), frozenset({"B2"}))])
    assert m.precision == 0.0 and m.clean == 0
    assert m.misanchored == ("R1",)


def test_anchor_precision_is_a_rate_over_claims() -> None:
    m = anchor_precision(
        [
            AnchorObservation("R1", ("B2",), frozenset({"B2"})),  # clean
            AnchorObservation("R2", ("B1",), frozenset({"B3"})),  # false anchor
        ]
    )
    assert m.precision == pytest.approx(0.5)
    assert m.misanchored == ("R2",)


def test_anchor_precision_empty_acceptable_means_any_citation_is_false() -> None:
    # A requirement no block genuinely supports (label = empty set): any anchor is a false anchor —
    # e.g. a should-be-unsupported requirement the model false-supported with a real block.
    m = anchor_precision([AnchorObservation("R1", ("B2",), frozenset())])
    assert m.precision == 0.0 and m.misanchored == ("R1",)


def test_anchor_precision_a_mixed_citation_is_not_clean() -> None:
    # One right block AND one off-target block: showing the recruiter a garbage anchor alongside a
    # real one is still an evidence-quality defect, so the strict rule counts it as mis-anchored.
    m = anchor_precision([AnchorObservation("R1", ("B1", "B2"), frozenset({"B2"}))])
    assert m.precision == 0.0 and m.misanchored == ("R1",)


def test_anchor_precision_multiple_acceptable_blocks_all_cited_is_clean() -> None:
    m = anchor_precision([AnchorObservation("R1", ("B2", "B4"), frozenset({"B2", "B4"}))])
    assert m.precision == 1.0 and m.misanchored == ()


def test_anchor_precision_no_claims_is_vacuously_one_not_a_crash() -> None:
    # No supported/partial verdicts observed -> nothing was mis-anchored, so the gate
    # reads clean (a *missing* positive is a decision-accuracy miss, measured by score(), not here).
    m = anchor_precision([])
    assert m.claims == 0 and m.clean == 0 and m.precision == 1.0 and m.misanchored == ()
