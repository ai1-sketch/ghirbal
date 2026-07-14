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

_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")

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


@dataclass(frozen=True)
class Block:
    id: BlockId
    text: str


def segment_blocks(text: str) -> tuple[Block, ...]:
    """Sanitize and split extracted text into id-addressed blocks, one per paragraph.

    IDs are assigned deterministically (B1, B2, ...) so evidence anchors are stable
    within an analysis (INV-6). NOTE (ADR-0011 deferral): content-hashed IDs that
    survive re-parse are only needed once we cache/compare across analyses; the
    stored evidence *text* already makes evidence robust to re-parsing.
    """
    clean = strip_invisible(text)
    paragraphs = [p.strip() for p in _PARAGRAPH_BREAK.split(clean) if p.strip()]
    return tuple(Block(BlockId(f"B{i}"), para) for i, para in enumerate(paragraphs, start=1))
