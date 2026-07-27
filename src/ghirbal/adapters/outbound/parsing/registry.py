"""Routes a document to the right parser by file extension (R-ARCH-5).

Adding a new FORMAT is a new adapter — never a core edit (ADR-0011), and never a second place to
write the extension down either: ``from_parsers`` BUILDS this table from each adapter's own
``SUPPORTED_SUFFIXES``, so the format knowledge lives with the code that implements the format.
Hand-keeping the map beside the adapters is what produced the drift this docstring used to
describe: a synonym (".markdown" -> the text parser) added in one place and not the other routes
correctly and then fails at parse time with UnsupportedFormat, blaming the candidate's file.
"""

from __future__ import annotations

from pathlib import Path

from ghirbal.application.ports.document import DocumentParser, RoutableParser
from ghirbal.domain.cv import ParseResult
from ghirbal.domain.errors import UnsupportedFormat


class RegistryDocumentParser:
    def __init__(self, by_extension: dict[str, DocumentParser]) -> None:
        self._by_extension = {ext.lower(): parser for ext, parser in by_extension.items()}

    @property
    def SUPPORTED_SUFFIXES(self) -> frozenset[str]:
        """A router owns no format either; it accepts exactly what it was built to route."""
        return frozenset(self._by_extension)

    @classmethod
    def from_parsers(cls, *parsers: RoutableParser) -> RegistryDocumentParser:
        """Build the routing table FROM the adapters, so an extension is written down ONCE.

        A suffix claimed by two adapters is a STARTUP crash, never a silent last-one-wins: which
        parser reads a .docx must not depend on dict insertion order (R-ARCH-5, ADR-0011).
        """
        by_extension: dict[str, DocumentParser] = {}
        for parser in parsers:
            for suffix in parser.SUPPORTED_SUFFIXES:
                claimed = by_extension.setdefault(suffix.lower(), parser)
                if claimed is not parser:
                    raise ValueError(f"{suffix} is claimed by two parsers")
        return cls(by_extension)

    def parse(self, data: bytes, filename: str) -> ParseResult:
        parser = self._by_extension.get(Path(filename).suffix.lower())
        if parser is None:
            raise UnsupportedFormat(filename)
        return parser.parse(data, filename)
