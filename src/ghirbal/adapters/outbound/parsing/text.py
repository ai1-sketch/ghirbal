"""A dependency-free parser for plain-text / Markdown CVs (a DocumentParser adapter).

The first real parser behind the port. PDF/DOCX adapters are added as siblings.
Input is treated as hostile (INV-9): a byte budget (R-SEC-2), only known extensions,
strict UTF-8 decode, and a fail-closed error when nothing usable is extracted (INV-4).
"""

from __future__ import annotations

from ghirbal.domain.cv import ParseResult, input_injection_suspected, segment_blocks
from ghirbal.domain.errors import ExtractionError, ResourceLimitExceeded, UnsupportedFormat
from ghirbal.domain.limits import MAX_CV_BYTES

_SUPPORTED = (".txt", ".md")


class TextDocumentParser:
    def __init__(self, max_bytes: int = MAX_CV_BYTES) -> None:
        self._max_bytes = max_bytes

    def parse(self, data: bytes, filename: str) -> ParseResult:
        if len(data) > self._max_bytes:
            raise ResourceLimitExceeded(
                f"{filename}: {len(data)} bytes exceeds the {self._max_bytes}-byte budget"
            )
        if not filename.lower().endswith(_SUPPORTED):
            raise UnsupportedFormat(filename)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ExtractionError(filename) from exc
        blocks = segment_blocks(text)
        if not blocks:
            raise ExtractionError(f"{filename}: no text extracted")
        return ParseResult(blocks, input_injection_suspected(text))
