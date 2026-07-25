"""Routes a document to the right parser by file extension (R-ARCH-5).

Adding a new FORMAT is a new adapter + one entry here — never a core edit (ADR-0011). Adding an
extension SYNONYM for an EXISTING adapter (e.g. ".markdown" -> the text parser) is NOT one entry
here: each parser re-validates its own suffix whitelist (defense-in-depth — parsers are also invoked
directly inside the subprocess worker), so a synonym must be added to that adapter too, or the
registered extension routes correctly and then fails at parse time with UnsupportedFormat.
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
