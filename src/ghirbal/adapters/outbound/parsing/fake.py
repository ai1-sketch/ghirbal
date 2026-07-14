"""A fake document parser that returns canned blocks — for tests and demos."""

from __future__ import annotations

from ghirbal.domain.cv import Block, ParseResult


class FakeDocumentParser:
    def __init__(self, blocks: tuple[Block, ...], injection_suspected: bool = False) -> None:
        self._blocks = blocks
        self._injection_suspected = injection_suspected

    def parse(self, data: bytes, filename: str) -> ParseResult:
        _ = (data, filename)  # canned output regardless of input
        return ParseResult(self._blocks, self._injection_suspected)
