"""The entailment quantity guard: skip grounding for DURATIONS, run it for numbered certs (0027).

Pure-regex tests (no model, run in the default gate). They exercise _is_duration -- the exact
predicate check() uses (normalize harakat, then unit-match) -- so a regression here mirrors one in
production. The rationale for each choice lives once, next to _QUANTITY in onnx.py (SSOT); this file
pins the behaviour, not the reasons.
"""

from __future__ import annotations

import pytest

from ghirbal.adapters.outbound.entailment.onnx import _is_duration


@pytest.mark.parametrize(
    "hypothesis",
    [
        "5 years of Python",
        "five years experience",
        "خمس سنوات خبرة",
        "٥ سنوات",
        # سنين — the common spelled-out Gulf plural of "year"
        "خمس سنين خبرة",
        "سنتين خبرة",
        # شهرين — dual "two months" (ي is a word char, so \bشهر\b cannot reach it)
        "شهرين تدريب",
        # accusative عاماً behind an Arabic-Indic number -- \d removal must not drop this
        "خبرة لا تقل عن ١٢ عاماً",
        # عامان — dual nominative "two years"
        "عامان من الخبرة",
    ],
)
def test_a_duration_requirement_is_skipped_because_nli_cannot_compare_amounts(
    hypothesis: str,
) -> None:
    assert _is_duration(hypothesis) is True


@pytest.mark.parametrize(
    "hypothesis",
    [
        "ISO 27001 Lead Auditor certification",
        "شهادة الأيزو 27001",
        "Java 17",
        "CCNA 200-301",
        "AutoCAD 2021",
        "AWS certification",  # no number at all
        "Python programming",
    ],
)
def test_a_numbered_certification_is_still_grounding_checked(hypothesis: str) -> None:
    # A bare digit once matched the "27001"/"17" and skipped grounding -- re-opening a poisoned
    # verdict-flip on every numbered cert. Keying on the duration UNIT leaves these to the check.
    assert _is_duration(hypothesis) is False
