"""Contract suite for the DocumentParser port — every parser must pass it (R-ARCH-4)."""

from __future__ import annotations

import pytest

from ghirbal.adapters.outbound.parsing.fake import FakeDocumentParser
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.application.ports.document import DocumentParser
from ghirbal.domain.cv import Block
from ghirbal.domain.value_objects import BlockId


def _parsers() -> list[DocumentParser]:
    return [FakeDocumentParser((Block(BlockId("B1"), "hello"),)), TextDocumentParser()]


@pytest.fixture(params=_parsers(), ids=lambda p: type(p).__name__)
def parser(request: pytest.FixtureRequest) -> DocumentParser:
    return request.param


def test_parse_returns_nonempty_blocks_with_ids(parser: DocumentParser) -> None:
    result = parser.parse(b"first paragraph\n\nsecond paragraph", "cv.txt")
    assert len(result.blocks) >= 1
    assert all(isinstance(b, Block) and b.id and b.text for b in result.blocks)
