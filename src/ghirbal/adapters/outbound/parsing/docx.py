"""DOCX parser adapter (python-docx) — a sibling of the text/PDF parsers (ADR-0006).

Extracts paragraph and table-cell text. Text boxes, headers, and footers are not
yet extracted (a documented gap to revisit). Input is hostile (INV-9): a byte
budget, and any package error becomes a clean ExtractionError.
"""
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# ^ python-docx ships no type stubs; its use is confined to this adapter (R-ARCH-1).

from __future__ import annotations

import io
import zipfile

from docx import Document
from docx.opc.exceptions import PackageNotFoundError

from ghirbal.domain.cv import ParseResult, has_injection_markers, segment_blocks
from ghirbal.domain.errors import ExtractionError, ResourceLimitExceeded, UnsupportedFormat

_DEFAULT_MAX_BYTES = 5_000_000
# A DOCX is a zip; the byte budget bounds only the COMPRESSED input. Bound the decompression too, so
# a zip-bomb (tiny compressed, huge inflated) can't OOM the process (INV-7, R-SEC-2).
_MAX_UNCOMPRESSED = 50_000_000
_MAX_ENTRIES = 2_000
_MAX_RATIO = 200


class DocxDocumentParser:
    def __init__(self, max_bytes: int = _DEFAULT_MAX_BYTES) -> None:
        self._max_bytes = max_bytes

    def parse(self, data: bytes, filename: str) -> ParseResult:
        if len(data) > self._max_bytes:
            raise ResourceLimitExceeded(
                f"{filename}: {len(data)} bytes exceeds the {self._max_bytes}-byte budget"
            )
        if not filename.lower().endswith(".docx"):
            raise UnsupportedFormat(filename)
        try:
            text = _extract_text(data)
        except (PackageNotFoundError, zipfile.BadZipFile, KeyError, ValueError) as exc:
            raise ExtractionError(f"{filename}: could not read DOCX") from exc
        blocks = segment_blocks(text)
        if not blocks:
            raise ExtractionError(f"{filename}: no text extracted")
        return ParseResult(blocks, has_injection_markers(text))


def _guard_zip(data: bytes) -> None:
    # Inspect the archive's declared sizes BEFORE python-docx inflates it. A BadZipFile here
    # propagates to parse() -> ExtractionError; a bomb raises ResourceLimitExceeded (fail closed).
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        infos = archive.infolist()
        if len(infos) > _MAX_ENTRIES:
            raise ResourceLimitExceeded(f"docx: {len(infos)} zip entries over budget")
        total = sum(i.file_size for i in infos)
        if total > _MAX_UNCOMPRESSED:
            raise ResourceLimitExceeded(f"docx: {total} uncompressed bytes over budget")
        for info in infos:
            if info.compress_size > 0 and info.file_size // info.compress_size > _MAX_RATIO:
                raise ResourceLimitExceeded(f"docx: compression ratio over {_MAX_RATIO}")


def _extract_text(data: bytes) -> str:
    _guard_zip(data)  # bound decompression before python-docx opens the zip (INV-7)
    document = Document(io.BytesIO(data))
    parts: list[str] = [p.text for p in document.paragraphs if p.text.strip()]
    for table in document.tables:
        for row in table.rows:
            parts.extend(cell.text for cell in row.cells if cell.text.strip())
    return "\n\n".join(parts)
