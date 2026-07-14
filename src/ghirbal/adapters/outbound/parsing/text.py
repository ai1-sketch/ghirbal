"""A dependency-free parser for plain-text / Markdown CVs (a DocumentParser adapter).

The first real parser behind the port. PDF/DOCX adapters are added as siblings.
Input is treated as hostile (INV-9): only known extensions, strict UTF-8 decode,
and a fail-closed error when nothing usable is extracted (INV-4).
"""

from __future__ import annotations

from ghirbal.domain.cv import Block, segment_blocks
from ghirbal.domain.errors import ExtractionError, UnsupportedFormat

_SUPPORTED = (".txt", ".md")


class TextDocumentParser:
    def parse(self, data: bytes, filename: str) -> tuple[Block, ...]:
        if not filename.lower().endswith(_SUPPORTED):
            raise UnsupportedFormat(filename)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ExtractionError(filename) from exc
        blocks = segment_blocks(text)
        if not blocks:
            raise ExtractionError(f"{filename}: no text extracted")
        return blocks
