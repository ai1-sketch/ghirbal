"""The entailment quantity guard: skip grounding for DURATIONS, run it for numbered certs (0027).

Pure-regex tests (no model, run in the default gate). They exercise _is_duration -- the exact
predicate check() uses (every normalised spelling, then unit-match) -- so a regression here mirrors
one in production. The rationale for each choice lives once, next to _QUANTITY in onnx.py (SSOT);
this file pins the behaviour, not the reasons.

It also owns the adapter's two DERIVED code-point decisions (audit C07/C45): the abstention must
survive the same boundary destruction the injection detector survives (it is the second consumer of
the one normalisation SSOT), and the Arabic/English hypothesis FRAME must be chosen by a letter
predicate rather than a literal range -- a wrong frame quietly penalises the applicants it exists
to serve. Both are swept over the space, not sampled.
"""

from __future__ import annotations

import unicodedata

import pytest

from ghirbal.adapters.outbound.entailment.onnx import (
    _as_hypothesis,
    _is_arabic_letter,
    _is_duration,
)
from ghirbal.domain.text_sanitize import _SEPARATOR_TO_SPACE, NFKC_SPACE_INSERTERS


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


_KASHIDA = "ـ"
_WEDGES = sorted(frozenset(_SEPARATOR_TO_SPACE | NFKC_SPACE_INSERTERS) | {_KASHIDA})
_DURATIONS = ("5 years of accounting experience", "خبرة 5 سنوات في المحاسبة", "عامان من الخبرة")
_CERTIFICATIONS = ("ISO 27001 Lead Auditor certification", "شهادة الأيزو 27001", "Java 17")


def _wedge_inside(text: str, char: str) -> str:
    for word in text.split():
        if len(word) >= 4:
            return text.replace(word, word[:3] + char + word[3:], 1)
    return text


@pytest.mark.parametrize("hypothesis", _DURATIONS)
def test_the_abstention_survives_every_boundary_wedge_the_detector_does(hypothesis: str) -> None:
    """C07: this guard is the SECOND consumer of the shared normalisation, and it FAILED OPEN.

    Wired to the bare decoration strip while the detector moved to the variant expansion, it lost
    the abstention to a single kashida -- which is not an attack but what justified Arabic Word text
    and a PDF-pasted JD line simply contain -- and NLI was then asked the duration question this
    adapter's own docstring says it cannot answer. The hypothesis is the human's rubric line, so
    there is no attacker to blame for the miss. Swept over the derived wedge alphabet in both
    placements, because which one a rubric line happens to carry is not ours to choose.
    """
    for char in _WEDGES:
        fused = hypothesis.replace(" ", char)
        assert _is_duration(fused) is True, f"FUSE U+{ord(char):04X} disabled the abstention"
        split = _wedge_inside(hypothesis, char)
        assert _is_duration(split) is True, f"SPLIT U+{ord(char):04X} disabled the abstention"


@pytest.mark.parametrize("hypothesis", _CERTIFICATIONS)
def test_a_wedged_numbered_certification_is_still_grounding_checked(hypothesis: str) -> None:
    # ...and the widened reading must not swing the other way: a numbered cert stays grounded under
    # every wedge, or the ADR-0027 defence silently disappears for the lines it protects most.
    for char in _WEDGES:
        assert _is_duration(hypothesis.replace(" ", char)) is False, f"U+{ord(char):04X} over-skips"


def _arabic_code_points() -> list[str]:
    """Every code point Unicode itself names ARABIC — the set, not a range someone wrote down."""
    return [chr(cp) for cp in range(0x110000) if "ARABIC" in unicodedata.name(chr(cp), "")]


def test_the_arabic_frame_is_chosen_by_letters_only_never_by_digits_or_punctuation() -> None:
    """C45: the frame predicate swept over the whole Arabic block set, in both directions.

    ``[؀-ۿ]`` was wrong twice over: it held 103 non-letters, so ONE Arabic comma in a bilingual
    Gulf line ("AWS certification, PMP، ITIL") wrapped English text in the Arabic frame -- measured
    worse, and exactly the quiet penalty on our own market this frame exists to remove; and it
    stopped at U+06FF, so Arabic Supplement, Extended-A and the presentation forms out of a pasted
    PDF were read as not-Arabic at all. Membership is pinned by CATEGORY over the derived set, so a
    widening in either direction is a readable failure here rather than a silent scoring change.
    """
    arabic = _arabic_code_points()
    assert len(arabic) > 1_000, "the derivation collapsed — unicodedata should name ~1.3k of these"
    letters = [char for char in arabic if _is_arabic_letter(char)]
    assert len(letters) > 1_000, "no Arabic letter is recognised — the frame would never be Arabic"
    wrong_kind = [
        f"U+{ord(char):04X}" for char in letters if unicodedata.category(char) not in ("Lo", "Lm")
    ]
    assert wrong_kind == [], f"non-letters classified as Arabic letters: {wrong_kind[:10]}"
    not_letters = [char for char in arabic if unicodedata.category(char)[0] in ("N", "P", "M")]
    framed = [
        f"U+{ord(char):04X}"
        for char in not_letters
        if _as_hypothesis(f"AWS certification{char} PMP").startswith("المرشح")
    ]
    assert framed == [], f"a digit/punctuation/mark alone chose the Arabic frame: {framed[:10]}"
    for char in letters:
        assert _as_hypothesis(char).startswith("المرشح"), f"U+{ord(char):04X} missed the frame"
