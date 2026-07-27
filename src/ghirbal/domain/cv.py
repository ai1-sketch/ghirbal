"""A CV as segmented, id-addressed blocks (ADR-0004, R-ARCH-8).

Evidence is anchored to a Block by its stable id — never a line number. Extracted
text is sanitized first: zero-width and bidi-control characters are removed so they
cannot hide instructions or spoof evidence (INV-7).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ghirbal.domain.errors import ResourceLimitExceeded
from ghirbal.domain.limits import MAX_CV_BLOCKS
from ghirbal.domain.untrusted_text import strip_invisible
from ghirbal.domain.value_objects import BlockId

# Split on ANY run of line breaks, not only blank lines. Real CVs — especially PDFs (the extractor
# emits one visual line per "\n") — rarely put a blank line between logical lines, so a blank-only
# split collapsed a whole page/CV into ONE block and every requirement anchored to the same giant
# block, defeating evidence granularity (INV-3; core review MEDIUM). Blank-line-separated inputs are
# unaffected ("a\n\nb" still yields two blocks).
_BLOCK_BREAK = re.compile(r"[\r\n]+")


@dataclass(frozen=True)
class Block:
    id: BlockId
    text: str


@dataclass(frozen=True)
class ParseResult:
    """Parsed blocks, input-integrity flag, and the extractor identity used (INV-6/7)."""

    blocks: tuple[Block, ...]
    injection_suspected: bool = False
    extractor: str = "unknown"


def segment_blocks(text: str) -> tuple[Block, ...]:
    """Sanitize and split extracted text into id-addressed blocks, one per non-empty line/paragraph.

    IDs are assigned deterministically (B1, B2, ...) so evidence anchors are stable
    within an analysis (INV-6). NOTE (ADR-0011 deferral): content-hashed IDs that
    survive re-parse are only needed once we cache/compare across analyses; the
    stored evidence *text* already makes evidence robust to re-parsing.
    """
    clean = strip_invisible(text)
    parts = [p.strip() for p in _BLOCK_BREAK.split(clean) if p.strip()]
    # Bound the block COUNT, not just the total size (see MAX_CV_BLOCKS for the why). Over the cap
    # fails closed like the byte/char caps: a review row in a batch, a 413 on /analyze (INV-4).
    if len(parts) > MAX_CV_BLOCKS:
        raise ResourceLimitExceeded(f"{len(parts)} blocks exceeds the {MAX_CV_BLOCKS}-block budget")
    return tuple(Block(BlockId(f"B{i}"), part) for i, part in enumerate(parts, start=1))
