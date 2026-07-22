"""Unit tests for the golden-eval metrics (no model needed — runs in the normal suite)."""

from __future__ import annotations

import pytest

from .metrics import score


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
