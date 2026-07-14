"""A CV as segmented, id-addressed blocks (ADR-0004, R-ARCH-8).

Evidence is anchored to a Block by its stable id — never a line number.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ghirbal.domain.value_objects import BlockId

_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")


@dataclass(frozen=True)
class Block:
    id: BlockId
    text: str


def segment_blocks(text: str) -> tuple[Block, ...]:
    """Split extracted text into id-addressed blocks, one per paragraph.

    IDs are assigned deterministically (B1, B2, ...) so evidence anchors are stable
    and reproducible (INV-6). Layout-aware segmentation can replace this later
    without changing the Block contract.
    """
    paragraphs = [p.strip() for p in _PARAGRAPH_BREAK.split(text) if p.strip()]
    return tuple(Block(BlockId(f"B{i}"), para) for i, para in enumerate(paragraphs, start=1))
