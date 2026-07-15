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
_MAX_TEXT_CHARS = 200_000  # extracted-text ceiling, symmetric with the text-upload budget (R-SEC-2)


class DocxDocumentParser:
    def __init__(
        self,
        max_bytes: int = _DEFAULT_MAX_BYTES,
        *,
        max_uncompressed: int = _MAX_UNCOMPRESSED,
        max_entries: int = _MAX_ENTRIES,
        max_ratio: int = _MAX_RATIO,
        max_text_chars: int = _MAX_TEXT_CHARS,
    ) -> None:
        self._max_bytes = max_bytes
        self._max_uncompressed = max_uncompressed
        self._max_entries = max_entries
        self._max_ratio = max_ratio
        self._max_text_chars = max_text_chars

    def parse(self, data: bytes, filename: str) -> ParseResult:
        if len(data) > self._max_bytes:
            raise ResourceLimitExceeded(
                f"{filename}: {len(data)} bytes exceeds the {self._max_bytes}-byte budget"
            )
        if not filename.lower().endswith(".docx"):
            raise UnsupportedFormat(filename)
        try:
            text = self._extract_text(data)
        except (PackageNotFoundError, zipfile.BadZipFile, KeyError, ValueError) as exc:
            raise ExtractionError(f"{filename}: could not read DOCX") from exc
        blocks = segment_blocks(text)
        if not blocks:
            raise ExtractionError(f"{filename}: no text extracted")
        return ParseResult(blocks, has_injection_markers(text))

    def _guard_zip(self, data: bytes) -> None:
        # Bound decompression BEFORE python-docx inflates it. ZipInfo.file_size is attacker-
        # controlled, so entry-count + ratio are a cheap first gate; the REAL bound is a capped
        # streaming read that aborts once the ACTUAL inflated bytes exceed the budget, so a lying
        # file_size can't slip past. BadZipFile -> parse()'s ExtractionError; a bomb fails closed.
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if len(infos) > self._max_entries:
                raise ResourceLimitExceeded(f"docx: {len(infos)} zip entries over budget")
            for info in infos:
                ratio = info.file_size // info.compress_size if info.compress_size > 0 else 0
                if ratio > self._max_ratio:
                    raise ResourceLimitExceeded("docx: compression ratio over budget")
            inflated = 0
            for info in infos:
                with archive.open(info) as member:
                    while chunk := member.read(65536):
                        inflated += len(chunk)
                        if inflated > self._max_uncompressed:
                            raise ResourceLimitExceeded("docx: decompressed size over budget")

    def _extract_text(self, data: bytes) -> str:
        self._guard_zip(data)  # bound decompression before python-docx opens the zip (INV-7)
        document = Document(io.BytesIO(data))
        parts: list[str] = []
        total = 0
        texts = [p.text for p in document.paragraphs]
        texts += [c.text for t in document.tables for r in t.rows for c in r.cells]
        for text in texts:
            if text.strip():
                parts.append(text)
            total += len(text)
            if total > self._max_text_chars:
                raise ResourceLimitExceeded("docx text over the char budget")
        return "\n\n".join(parts)
