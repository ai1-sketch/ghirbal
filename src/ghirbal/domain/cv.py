"""A CV as segmented, id-addressed blocks (ADR-0004, R-ARCH-8).

Evidence is anchored to a Block by its stable id — never a line number. Extracted
text is sanitized first: zero-width and bidi-control characters are removed so they
cannot hide instructions or spoof evidence (INV-7).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from ghirbal.domain.value_objects import BlockId

# Split on ANY run of line breaks, not only blank lines. Real CVs — especially PDFs (pdfium emits
# one visual line per single "\n") — rarely put a blank line between logical lines, so a blank-only
# split collapsed a whole page/CV into ONE block and every requirement anchored to the same giant
# block, defeating evidence granularity (INV-3; core review MEDIUM). Blank-line-separated inputs are
# unaffected ("a\n\nb" still yields two blocks).
_BLOCK_BREAK = re.compile(r"[\r\n]+")

# Whitespace controls kept for segmentation; every other format/control char is stripped.
_KEEP = frozenset("\t\n\r")


def strip_invisible(text: str) -> str:
    """Strip format/control characters that could hide spoofed instructions (INV-7).

    An allowlist by Unicode category, not an enumerated denylist: every ``Cf`` (zero-width,
    bidi controls, the Arabic letter mark, the invisible Tags block, ...) and every ``Cc``
    control is removed, keeping only the tab/newline/carriage-return that segmentation needs.
    Shared by segmentation and prompt assembly so every path near the model strips the same.
    """
    return "".join(ch for ch in text if ch in _KEEP or unicodedata.category(ch) not in ("Cf", "Cc"))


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


# Strong text-spoofing / instruction-smuggling code points (a subset of what we strip): bidi
# controls, the Arabic letter mark, and the invisible Tags block. Plain zero-width spaces are benign
# copy-paste artifacts and are NOT flagged, so review is not drowned in false positives.
_SUSPICIOUS = frozenset(
    {0x200E, 0x200F, 0x061C, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067, 0x2068, 0x2069}
)
_TAGS_BLOCK = range(0xE0000, 0xE0080)  # invisible Unicode Tags — an instruction-smuggling vector


def has_injection_markers(text: str) -> bool:
    """True if the text carries a fence-forgery run or a text-spoofing control char (INV-7).

    Flags a CV for review when it tried to inject: sanitization still neutralizes it, but a document
    that attacked the prompt should be seen by a human, never a silent strong fit. The fence check
    runs on the invisible-stripped text (what prompt assembly breaks), so a zero-width-split fence
    that collapses to "<<<"/">>>" is caught, not missed.
    """
    if FENCE_RUN.search(strip_invisible(text)) is not None:
        return True
    return any(ord(ch) in _SUSPICIOUS or ord(ch) in _TAGS_BLOCK for ch in text)


@dataclass(frozen=True)
class Block:
    id: BlockId
    text: str


@dataclass(frozen=True)
class ParseResult:
    """A parsed document: its blocks + whether the raw input carried injection markers (INV-7)."""

    blocks: tuple[Block, ...]
    injection_suspected: bool = False


def segment_blocks(text: str) -> tuple[Block, ...]:
    """Sanitize and split extracted text into id-addressed blocks, one per non-empty line/paragraph.

    IDs are assigned deterministically (B1, B2, ...) so evidence anchors are stable
    within an analysis (INV-6). NOTE (ADR-0011 deferral): content-hashed IDs that
    survive re-parse are only needed once we cache/compare across analyses; the
    stored evidence *text* already makes evidence robust to re-parsing.
    """
    clean = strip_invisible(text)
    parts = [p.strip() for p in _BLOCK_BREAK.split(clean) if p.strip()]
    return tuple(Block(BlockId(f"B{i}"), part) for i, part in enumerate(parts, start=1))
