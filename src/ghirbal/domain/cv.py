"""A CV as segmented, id-addressed blocks (ADR-0004, R-ARCH-8).

Evidence is anchored to a Block by its stable id — never a line number. Extracted
text is sanitized first: zero-width and bidi-control characters are removed so they
cannot hide instructions or spoof evidence (INV-7).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ghirbal.domain.value_objects import BlockId

_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")

# Zero-width and bidi-control code points stripped before segmentation (INV-7).
_INVISIBLE = {
    0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0xFEFF,
    0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
    0x2066, 0x2067, 0x2068, 0x2069,
}  # fmt: skip
_STRIP: dict[int, None] = dict.fromkeys(_INVISIBLE)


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
    clean = text.translate(_STRIP)
    paragraphs = [p.strip() for p in _PARAGRAPH_BREAK.split(clean) if p.strip()]
    return tuple(Block(BlockId(f"B{i}"), para) for i, para in enumerate(paragraphs, start=1))
