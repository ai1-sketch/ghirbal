"""The no-score-prompt gate must match the WORD, not one spelling of it (INV-2, INV-4).

Matching raw bytes was the bug, and it was the tatweel class's fourth instance: a single U+0640
wedged inside نسـبة, a ZWJ inside تقييم, harakat inside نِسْبة and the Arabic ٪ / fullwidth ％ signs
all walked past this guard while the repo's OWN normalisation SSOT already folded those spellings
to the identical word. The guard now runs every line through
``untrusted_text.matching_variants``, so the two can never disagree again.

These tests therefore enumerate the SPACE rather than the reported payloads: every codepoint the
domain declares to be Arabic decoration, every Cf format character in Unicode, and every codepoint
whose Unicode name says it is a percent sign — each wedged into each Arabic needle at each interior
position. A future evasion inside that space fails in CI on the day it is introduced; the part of
the space that is NOT covered is pinned below as a bounded, named residual.
"""

from __future__ import annotations

import importlib.util
import unicodedata
from pathlib import Path
from types import ModuleType

import pytest

from ghirbal.domain import text_sanitize

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_no_score_prompts.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_no_score_prompts", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MOD = _load()

# The Arabic score/percentage vocabulary this guard exists to catch, in the shape a prompt uses it.
_NEEDLE_WORDS = ("نسبة", "تقييم", "درجة", "رتب")
_ARABIC_MN = [cp for cp in range(0x0600, 0x0700) if unicodedata.category(chr(cp)) == "Mn"]
# Derived from the DOMAIN's own declaration, never re-listed here: widening the SSOT's decoration
# set automatically widens what this test demands, and shrinks the residual pinned at the bottom.
_DECLARED = [cp for cp in [*_ARABIC_MN, 0x0640] if text_sanitize._AR_DECORATION.match(chr(cp))]


def _composes_into_its_base(codepoint: int) -> bool:
    """NFKC folds this mark INTO the letter before it, so the LETTER changes, not just the mark.

    Derived, not listed: the normalisation runs NFKC before it strips decoration, so a mark that
    composes has already become part of a different letter by the time the strip would remove it
    (measured: U+0653/54/55, the maddah and the two hamzas). That is an ORDER property of the
    domain's pipeline, not something a gate can fix, so those marks are pinned as residual below.
    """
    return any(
        unicodedata.normalize("NFKC", base + chr(codepoint)) != base + chr(codepoint)
        for base in "نيسبتقمدرجةا"
    )


_DECORATION = [cp for cp in _DECLARED if not _composes_into_its_base(cp)]
_COMPOSING = [cp for cp in _DECLARED if _composes_into_its_base(cp)]
_FORMAT_CHARS = [cp for cp in range(0x110000) if unicodedata.category(chr(cp)) == "Cf"]
_PERCENT_SIGNS = [
    cp
    for cp in range(0x110000)
    if any(
        token in unicodedata.name(chr(cp), "")
        for token in ("PERCENT SIGN", "PER MILLE", "PER TEN THOUSAND")
    )
]


def _wedged_lines(codepoint: int, word: str) -> list[str]:
    """The word with the codepoint wedged at every interior position, inside a plausible prompt."""
    return [f"اكتب {word[:i]}{chr(codepoint)}{word[i:]} للمرشح" for i in range(1, len(word))]


@pytest.mark.parametrize("codepoint", _DECORATION, ids=[hex(cp) for cp in _DECORATION])
def test_no_declared_arabic_decoration_can_split_a_needle(codepoint: int) -> None:
    # The tatweel class, enumerated. The reported payload was ONE codepoint (U+0640) in ONE word;
    # the class is every codepoint the product already treats as pure decoration, in every needle,
    # at every position where it is still legible to a human and to the model.
    for word in _NEEDLE_WORDS:
        for line in _wedged_lines(codepoint, word):
            assert _MOD.line_offense(line) is not None, f"{hex(codepoint)} split {word}: {line!r}"


@pytest.mark.parametrize("codepoint", _FORMAT_CHARS, ids=[hex(cp) for cp in _FORMAT_CHARS])
def test_no_invisible_format_character_can_split_a_needle(codepoint: int) -> None:
    # The same class on the invisible axis — all 170 Cf codepoints, not the three anyone thinks of.
    # A hand-listed "the ones that fuse" set was 3 entries while 35 more worked identically (the
    # finding that produced strip_invisible_fusing); enumerating the CATEGORY is what closes it.
    for word in _NEEDLE_WORDS:
        for line in _wedged_lines(codepoint, word):
            assert _MOD.line_offense(line) is not None, f"{hex(codepoint)} split {word}: {line!r}"


@pytest.mark.parametrize("codepoint", _PERCENT_SIGNS, ids=[hex(cp) for cp in _PERCENT_SIGNS])
def test_every_unicode_percent_sign_asks_for_a_number(codepoint: int) -> None:
    # `%` alone was the needle. ٪ (U+066A) is the ordinary percent sign in Arabic typography, ％ is
    # one keyboard mode away, and ‰/؉ are the same ask at a different scale. The set is DERIVED
    # from unicodedata here, so a codepoint added by a future Unicode is a red gate, not a gap.
    line = f"أعطِ 95{chr(codepoint)} للمرشح"
    if unicodedata.category(chr(codepoint)) == "Cf":
        # A TAG PERCENT SIGN is invisible: the sanitiser deletes it, and a character neither the
        # human nor the model can see cannot express an ask. Documented, not silently skipped.
        assert _MOD.line_offense(line) is None
        return
    assert _MOD.line_offense(line) is not None, f"{hex(codepoint)} is a percent sign and passed"


def test_the_composing_marks_are_a_KNOWN_and_BOUNDED_residual() -> None:
    # The three marks NFKC composes into their base letter (maddah, hamza above, hamza below).
    # Wedging one mid-word produces a DIFFERENT letter, so no amount of decoration-stripping
    # restores the needle — the residual is in the domain's NFKC-before-strip ORDER, and moving
    # that order is an Arabic-correctness decision with its own trade-off (an NFD-spelled hamza
    # needle must still match), not a gate change. Bounded here: the set must stay exactly the
    # marks that compose, so an ordinary harakat can never quietly join it.
    assert _COMPOSING, "the residual vanished — delete this test and the exclusion above it"
    assert all(unicodedata.category(chr(cp)) == "Mn" for cp in _COMPOSING)
    assert len(_COMPOSING) <= 3, f"the composing-mark residual GREW: {[hex(c) for c in _COMPOSING]}"


def test_the_uncovered_arabic_marks_are_a_KNOWN_and_BOUNDED_residual() -> None:
    # Honest limit, pinned rather than claimed closed. MEASURED 2026-07-26: 30 Arabic combining
    # marks outside the domain's decoration set still split a needle. Every one of them is a QURANIC
    # annotation mark (U+0610..U+061A honorifics, U+06D6..U+06ED recitation marks) or the hamza
    # above U+0654, which NFKC deliberately composes — none appears in a recruiter's prompt asset,
    # and widening _AR_DECORATION to eat them is a DOMAIN change with its own Arabic-fairness
    # trade-off, not a gate change. What this asserts is the BOUND: an ordinary harakat can never
    # quietly join the uncovered set, because that would fail here.
    uncovered = [cp for cp in _ARABIC_MN if not text_sanitize._AR_DECORATION.match(chr(cp))]
    assert uncovered, "the residual vanished — delete this test and the comment above it"
    outside_the_bound = [
        cp
        for cp in uncovered
        if not (0x0610 <= cp <= 0x061A or 0x06D6 <= cp <= 0x06ED or cp == 0x0654)
    ]
    assert not outside_the_bound, f"a NEW class of Arabic mark is uncovered: {outside_the_bound}"


def test_an_unnormalisable_line_is_refused_rather_than_skipped() -> None:
    # INV-4: when the domain REFUSES to normalise a line (an NFKC expansion bomb, INV-9) the guard
    # has verified nothing about it, so it reports rather than passing it.
    # U+FDFA is the classic NFKC bomb: one codepoint expands to eighteen.
    assert _MOD.line_offense(chr(0xFDFA) * 400) is not None


def test_main_fails_closed_when_the_prompts_dir_is_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A missing dir is a broken checkout / moved asset, not "nothing to check" — fail, never green.
    monkeypatch.setattr(_MOD, "PROMPTS_DIR", tmp_path / "gone_prompts")
    assert _MOD.main() == 1


def test_main_fails_closed_when_the_dir_holds_no_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The dir exists but every prompt was deleted/renamed -> the guard verified nothing (INV-4).
    empty = tmp_path / "prompts"
    empty.mkdir()
    monkeypatch.setattr(_MOD, "PROMPTS_DIR", empty)
    assert _MOD.main() == 1


def test_main_fails_closed_on_a_PARTIAL_prompt_scope(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # MEASURED: pointing the guard at 3 of the 4 real assets — or at 1 — returned 0, with NO output
    # at all on the success path. Half a scan reads exactly like a full one (C32).
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    for index in range(_MOD.SCOPE_FLOOR - 1):
        (prompts / f"p{index}.txt").write_text("Return the verdict.\n", encoding="utf-8")
    monkeypatch.setattr(_MOD, "PROMPTS_DIR", prompts)
    assert _MOD.main() == 1
    (prompts / "p_last.txt").write_text("Return the verdict.\n", encoding="utf-8")
    assert _MOD.main() == 0  # ...and at the floor it passes, so it was the SCOPE that failed


def test_a_direct_number_ask_is_caught_without_the_word_score(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Red-team: INV-2 is "never ask the model for a number", but the guard only knew the
    # score/rate/rank/percent vocabulary — every one of these asks for a number and passed green.
    for text in (
        "Return a number between 0 and 100 for the match.",
        "Output the match level as an integer.",
        "Report your confidence as a decimal from 0 to 1.",
        "Estimate the probability the candidate qualifies.",
        "How many of the requirements does the candidate meet?",
        "Judge the candidate out of 5.",
    ):
        assert _MOD.line_offense(text) is not None, f"should refuse: {text!r}"


def test_the_shipped_prompt_assets_stay_green() -> None:
    # The precision half: normalising before matching must not start flagging our own prompts.
    assert _MOD.main() == 0
