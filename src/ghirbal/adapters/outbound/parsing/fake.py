"""A fake document parser that returns canned blocks — for tests and demos."""

from __future__ import annotations

from ghirbal.domain.cv import Block


class FakeDocumentParser:
    def __init__(self, blocks: tuple[Block, ...]) -> None:
        self._blocks = blocks

    def parse(self, data: bytes, filename: str) -> tuple[Block, ...]:
        _ = (data, filename)  # canned output regardless of input
        return self._blocks
