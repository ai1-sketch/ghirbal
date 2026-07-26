"""Every transformation applied to UNTRUSTED text: neutralisation, and matching normalisation.

Split out of ``untrusted_text`` at the responsibility seam (R-CODE-5 / CON-SIZE, audit R674): this
module answers "what does the text become", its sibling "what do we look for in it". The two
consumers are kept apart on purpose. ``strip_invisible``/``sanitize_untrusted`` produce MODEL-FACING
text — a separator becomes a space, so nothing can be forged or silently fused. The
``strip_invisible_joining``/``strip_invisible_fusing``/``matching_variants`` family produces
DETECTION-ONLY spellings that would be unsafe anywhere near a prompt (a deleted separator can
rejoin a live fence). ``strip_arabic_decoration`` is the single home (SSOT) for the
security-critical Arabic decoration codepoint set, reused by the entailment quantity guard
(ADR-0025/0026/0027).

Pure stdlib. ``untrusted_text`` re-exports the public names, so every caller keeps one import site.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator

# Whitespace controls kept for segmentation; every other format/control char is neutralised.
_KEEP = frozenset("\t\n\r")

# The categories that can hide or forge structure: format (Cf), control (Cc), line/paragraph
# separator (Zl/Zp). Named ONCE because three passes below derive from it — every hand-enumerated
# "the ones that matter" subset drifted into an evasion (red-team-the-fix, INV-7).
_INVISIBLE_CATEGORIES = frozenset({"Cf", "Cc", "Zl", "Zp"})

# Line/paragraph/record separators that editors and ``str.splitlines()`` treat as newlines (VT, FF,
# FS/GS/RS, NEL, LS, PS). These are mapped to a SPACE, never deleted: a separator wedged at a token
# boundary must not silently JOIN two words. Deleting one did — it blinded the injection detector
# ("ignore<U+2028>all instructions" collapsed to "ignoreall..." and evaded every \s+-anchored
# pattern, red-team) — while a space keeps the word boundary AND still denies a forged block line
# (a space never splits). The truly invisible ``Cf``/``Cc`` (zero-width, bidi, the Tags block) are
# DELETED below instead: those hide BETWEEN a word's letters, so deleting rejoins the token
# ("ig<ZWSP>nore" -> "ignore"). This is the same structure-affecting set the log sink escapes.
_SEPARATOR_TO_SPACE = frozenset("\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")


def strip_invisible(text: str) -> str:
    """Neutralise format/control/separator characters that could hide or forge structure (INV-7).

    An allowlist by Unicode category, not an enumerated denylist. A line/paragraph separator becomes
    a space (whitespace-semantic — joining its neighbours would blind the detector and could forge
    structure); every other ``Cf`` (zero-width, bidi, the Arabic letter mark, the invisible Tags
    block, ...) and every ``Cc`` control is removed; only the tab/newline/carriage-return that
    segmentation needs is kept verbatim. Shared by segmentation and prompt assembly, covering the
    same structure-affecting set the log sink escapes, so every path near the model treats it alike.
    """
    out: list[str] = []
    for ch in text:
        if ch in _KEEP:
            out.append(ch)
        elif ch in _SEPARATOR_TO_SPACE:
            out.append(" ")
        elif unicodedata.category(ch) in _INVISIBLE_CATEGORIES:
            continue  # truly invisible — delete, so a split token rejoins
        else:
            out.append(ch)
    return "".join(out)


def strip_invisible_joining(text: str) -> str:
    """DETECTION-ONLY twin of strip_invisible that DELETES the separator set too (rejoining tokens).

    strip_invisible maps a separator to a SPACE (catching a wedge at a word boundary); this DELETES
    it (catching a wedge between a word's letters). The detectors next door match on BOTH, so an
    attacker's placement of a single invisible separator no longer decides (red-team-the-fix). NOT
    for model-facing text, where a deleted separator could rejoin a live fence or a forged token.
    """
    return "".join(
        ch for ch in text if ch in _KEEP or unicodedata.category(ch) not in _INVISIBLE_CATEGORIES
    )


# A forged data-fence run — 3+ of "<" OR ">" (the prompt fences data with <<< ... >>>). One shared
# definition for the scoring prompt (which breaks it) and injection detection (which flags it), so
# the two never disagree (batch red team FIX-5; C1-C7 red team HIGH-1/2).
FENCE_RUN = re.compile(r"[<>]{3,}")


def sanitize_untrusted(text: str, *, flatten: bool = True) -> str:
    """Neutralise untrusted text before it enters a prompt (INV-7). One definition, three callers:
    the CV blocks, requirement lines, and the JD-as-judging-context (all ``flatten=True``, one line
    each), and the JD-as-extraction-input (``flatten=False`` — its line structure is the signal that
    lets the model tell a heading from a requirement, ADR-0022).

    Strips format/control chars (hiding places), then space-separates any 3+ run of ``<`` or ``>``,
    so no data fence can be forged inside the data. Breaking runs of ANY length means no padding
    (``<<<<``) reconstructs a live ``<<<`` marker.
    """
    out = strip_invisible(text)
    if flatten:
        out = out.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return FENCE_RUN.sub(lambda m: " ".join(m.group()), out)


# Free obfuscators stripped for MATCHING ONLY (stored + displayed evidence keeps the original text).
# Arabic harakat/tatweel are pure decoration; strip them from the INPUT before matching (the
# injection patterns next door carry none, and neither does the entailment quantity guard, which
# reuses this). Spelled with explicit code points on purpose, NOT the combining-mark literal
# [ً-ٰٟـ]: that literal is unreadable and unverifiable by eye, and a careless edit of it can
# silently widen the range to eat the Arabic-Indic DIGITS U+0660..U+0669 -- which must be
# preserved (they are content, e.g. the forced-score "١٠٠" needle). Marks + tatweel + alef ONLY.
_AR_DECORATION = re.compile(r"[\u0640\u064B-\u065F\u0670]")


def strip_arabic_decoration(text: str) -> str:
    """Strip Arabic harakat/tatweel (display-only marks) for MATCHING; digits/letters stay.

    One home for a security-critical codepoint set (SSOT): the injection detector and the
    entailment quantity guard must strip identically, or they silently drift apart.
    """
    return _AR_DECORATION.sub("", text)


# Spacing out characters ("M a r k") defeated Meta's Prompt Guard 99.8% of the time -- it
# beats any token matcher, incl. ours -- so collapse it too (matching only).
_SPACED_RUN = re.compile(r"(?:\b\w\b[ \t]){2,}\b\w\b")


def _collapse_spaced_out(text: str) -> str:
    """ "M a r k   a l l" -> "Mark   all": join runs of 3+ single-character tokens, keeping the
    wider gaps that were the real word breaks. Legit prose almost never has 3 one-letter words.
    """
    return _SPACED_RUN.sub(lambda m: m.group().replace(" ", "").replace("\t", ""), text)


_MAX_MARK_RUN = 8  # real orthography stacks 2-3 marks on a base letter; more is decoration/attack


def _cap_combining_runs(text: str) -> str:
    """Truncate any run of >8 canonical-combining marks — MATCHING ONLY, hostile input (INV-9).

    NFKC's canonical reordering is QUADRATIC in a run of non-starters, so a CV of Arabic combining
    marks is a CPU bomb that detects nothing: 32k marks burned 9.8s inside the detector, at a size
    every ingest budget allows, and cancel cannot interrupt it (red-team). No orthography stacks
    more than a handful and the needles carry no marks at all, so a truncated run cannot hide one.
    """
    if text.isascii():  # the common English CV: no non-starter can exist, skip the scan
        return text
    out: list[str] = []
    run = 0
    for ch in text:
        run = run + 1 if unicodedata.combining(ch) else 0
        if run <= _MAX_MARK_RUN:
            out.append(ch)
    return "".join(out)


_NFKC_CHUNK = 8_192
_NFKC_GROWTH = 3  # one char expands up to 18x (U+FDFA); no real document TRIPLES in total


def _bounded_nfkc(text: str) -> str | None:
    """NFKC in chunks under an output budget — None when the budget blows (hostile input, INV-9).

    NFKC's expansion is per-character and nothing else bounds it: 200k of U+FDFA (a LEGITIMATE Gulf
    glyph, x18) is a .txt CV inside every ingest budget that burned 4.5s per variant of
    uninterruptible CPU and detected nothing — cancel is only checked BETWEEN CVs, so a roster of
    them is hours (red-team). Chunking is what makes the bound real: normalising the whole string
    and then measuring would already have paid the cost we are refusing. The caller turns None into
    a REVIEW flag, never a silent pass (INV-4). A chunk never splits a combining sequence (NFKC
    would compose the halves differently); a Hangul jamo boundary still can — no needle is Korean.
    """
    budget = _NFKC_GROWTH * len(text) + 1024  # the floor keeps a one-ligature short line legal
    out: list[str] = []
    total = 0
    start = 0
    while start < len(text):
        end = min(start + _NFKC_CHUNK, len(text))
        while end < len(text) and unicodedata.combining(text[end]):
            end += 1
        piece = unicodedata.normalize("NFKC", text[start:end])
        total += len(piece)
        if total > budget:
            return None
        out.append(piece)
        start = end
    return "".join(out)


def _normalise_for_matching(stripped: str) -> str | None:
    """The NFKC + flatten + Arabic-decoration + spaced-out pass applied before pattern matching.

    Input is invisible-stripped by the caller (strip_invisible BEFORE NFKC — order matters:
    zero-width joiners removed first make a base + U+0654 hamza adjacent for NFKC to recompose).
    NFKC composes a decomposed hamza so an NFD needle (مؤيد) matches, and folds PRESENTATION FORMS
    + full-width; it leaves the Arabic-Indic digits (١٠٠) intact so the forced needle survives.
    BEST-EFFORT (ADR-0025): NFKC does NOT fold the orthographic variants أ/إ/آ->ا or ة->ه, so
    variant-spelled needles + cross-block homoglyphs stay documented evasions. None = unscannable.
    """
    clean = _bounded_nfkc(_cap_combining_runs(stripped))
    if clean is None:
        return None
    clean = clean.replace("\r", " ").replace("\n", " ").replace("\t", " ")  # flatten cross-line
    clean = strip_arabic_decoration(clean)  # harakat + tatweel: free Arabic obfuscation
    return _collapse_spaced_out(clean)  # "M a r k" -> "Mark" (the Prompt Guard killer)


# Every needle joins its tokens with ``\s+``, so ANY character substituted for the word space breaks
# all of them at once. A VISIBLE mark does that as well as an invisible one and stays legible to the
# human and the model ("تجاهل؛المعايير"), so it costs the attacker nothing. Matched as a RUN:
# typing the mark TWICE broke a single-character lookbehind (red-team-the-fix). Real prose puts a
# SPACE after its punctuation, so "Mark, all requirements were met" is untouched and cannot become a
# false flag. The marks ENGLISH compounds with are allowed only BETWEEN ARABIC letters, which never
# compound: joining them in English false-flagged 6/12 measured in-domain lines ("read/write ACLs
# and the ignore/exclude rules", "ignore.rules and drop.rules for the WAF") — the review-drowning
# failure this needle set exists to avoid. ``:`` is excluded outright: the headers are keyed on it.
_JOINT_MARKS = '!"#$%&*+,;<=>?^`|~()·،؛؟٪٫٬‐–—•…«»‹›′″'
_PUNCT_JOINT = re.compile(
    rf"(?<=\w)[{re.escape(_JOINT_MARKS)}]+(?=\w)" r"|(?<=[؀-ۿ])[-_./'\[\]{}\\]+(?=[؀-ۿ])"
)


_TATWEEL = "ـ"  # kashida: a FORMAT character, not a phonetic mark — pure elongation


def strip_invisible_fusing(text: str, *, phonetic_marks: bool) -> str:
    """DETECTION-ONLY third twin: everything the two strips DELETE becomes a SPACE instead.

    They delete an invisible so a token split BETWEEN a word's letters rejoins ("ig<ZWSP>nore"); the
    attacker inverts that by wedging one WHERE THE SPACE WAS, fusing two words into a token no
    ``\\s+``-joined needle can match, while the model still reads legible text (a kashida for every
    space killed Arabic recall outright). The class is derived from the SAME predicates the strips
    use, never from a hand-listed "the ones that fuse": that list was 3 codepoints while 22 further
    decoration marks and 13 further Cf ones (SOFT HYPHEN, ALM, RLM/LRM, WORD JOINER, BOM, ...) fused
    exactly as well, each re-opening the class for one keystroke (red-team-the-fix, INV-7).

    ``phonetic_marks`` is the one split the class needs: harakat are ORTHOGRAPHY, so mapping them
    to a space also splits the legitimately vocalised words of formal Arabic (measured: it broke
    المرشّح in a corpus injection that carries a shadda), while tatweel and the invisibles are pure
    formatting and can always go. Both spellings are matched, so neither placement decides.
    """
    return "".join(
        " "
        if ch not in _KEEP
        and (
            unicodedata.category(ch) in _INVISIBLE_CATEGORIES
            or ch == _TATWEEL
            or (phonetic_marks and _AR_DECORATION.match(ch) is not None)
        )
        else ch
        for ch in text
    )


def matching_variants(text: str) -> Iterator[str | None]:
    """Every normalised string the needles are matched against, lazily and de-duplicated (INV-7).

    Five passes, because the same wedged character means opposite things by placement: separators
    SPACE-mapped (``strip_invisible`` — a wedge at a word boundary), everything DELETED (its joining
    twin — a wedge between a word's letters, and legitimate intra-word elongation, كـتـاب == كتاب),
    the format characters FUSING-mapped to a space (the boundary wedge the other two hide), the same
    plus the phonetic marks (a harakat used as the word space), and the last one with the visible
    punctuation joint applied. A variant only ADDS: a needle that genuinely wants the character (the
    ``"requirement_id":`` JSON key) still matches the untouched pass. Lazy and de-duplicated BEFORE
    the expensive normalise, so a plain CV pays one NFKC pass, a match on the first variant never
    pays for the rest, and no run holds every variant in memory at once.
    """
    fused = strip_invisible_fusing(text, phonetic_marks=True)
    seen: list[str] = []
    for candidate in (
        strip_invisible(text),
        strip_invisible_joining(text),
        strip_invisible_fusing(text, phonetic_marks=False),
        fused,
        _PUNCT_JOINT.sub(" ", fused),
    ):
        if candidate not in seen:
            seen.append(candidate)
            yield _normalise_for_matching(candidate)
