"""A fake document parser that returns canned blocks — for tests and demos."""

from __future__ import annotations

from ghirbal.domain.cv import Block, ParseResult


class FakeDocumentParser:
    # A canned double owns no format, so it claims no extension: RegistryDocumentParser.from_parsers
    # therefore cannot route real uploads to it even if one were handed in by mistake.
    SUPPORTED_SUFFIXES: frozenset[str] = frozenset()

    def __init__(self, blocks: tuple[Block, ...], injection_suspected: bool = False) -> None:
        self._blocks = blocks
        self._injection_suspected = injection_suspected

    def parse(self, data: bytes, filename: str) -> ParseResult:
        _ = (data, filename)  # canned output regardless of input
        return ParseResult(self._blocks, self._injection_suspected)
