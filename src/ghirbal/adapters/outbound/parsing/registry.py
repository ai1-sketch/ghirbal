"""Routes a document to the right parser by file extension (R-ARCH-5).

Adding a format is a new adapter + one entry here — never a core edit (ADR-0011).
"""

from __future__ import annotations

from pathlib import Path

from ghirbal.application.ports.document import DocumentParser
from ghirbal.domain.cv import ParseResult
from ghirbal.domain.errors import UnsupportedFormat


class RegistryDocumentParser:
    def __init__(self, by_extension: dict[str, DocumentParser]) -> None:
        self._by_extension = {ext.lower(): parser for ext, parser in by_extension.items()}

    def parse(self, data: bytes, filename: str) -> ParseResult:
        parser = self._by_extension.get(Path(filename).suffix.lower())
        if parser is None:
            raise UnsupportedFormat(filename)
        return parser.parse(data, filename)
