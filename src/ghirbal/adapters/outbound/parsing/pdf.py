"""PDF parser adapter (pypdfium2) — a sibling of the text parser (ADR-0012).

Text-layer extraction only. A PDF with no text is treated as a scan and fails
closed (ADR-0006); vision reading of scans lands with the real model backend.
Input is hostile (INV-9): a byte budget, and any library error becomes a clean
ExtractionError. All pypdfium2 use is isolated here (R-ARCH-1).
"""
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# ^ pypdfium2 (a PDFium C-binding) ships no type stubs; its use is confined to this adapter.

from __future__ import annotations

import pypdfium2 as pdfium

from ghirbal.domain.cv import ParseResult, has_injection_markers, segment_blocks
from ghirbal.domain.errors import ExtractionError, ResourceLimitExceeded, UnsupportedFormat

_DEFAULT_MAX_BYTES = 5_000_000
_MAX_PAGES = 200  # a real CV is a handful of pages; bound a page-bomb PDF (INV-7, R-SEC-2)
_MAX_TEXT_CHARS = 200_000  # extracted-text ceiling, symmetric with the text-upload budget (R-SEC-2)


class PdfDocumentParser:
    def __init__(
        self,
        max_bytes: int = _DEFAULT_MAX_BYTES,
        *,
        max_pages: int = _MAX_PAGES,
        max_text_chars: int = _MAX_TEXT_CHARS,
    ) -> None:
        self._max_bytes = max_bytes
        self._max_pages = max_pages
        self._max_text_chars = max_text_chars

    def parse(self, data: bytes, filename: str) -> ParseResult:
        if len(data) > self._max_bytes:
            raise ResourceLimitExceeded(
                f"{filename}: {len(data)} bytes exceeds the {self._max_bytes}-byte budget"
            )
        if not filename.lower().endswith(".pdf"):
            raise UnsupportedFormat(filename)
        try:
            text = self._extract_text(data)
        except pdfium.PdfiumError as exc:
            raise ExtractionError(f"{filename}: could not read PDF") from exc
        blocks = segment_blocks(text)
        if not blocks:
            raise ExtractionError(f"{filename}: no text extracted (scanned PDF not yet supported)")
        return ParseResult(blocks, has_injection_markers(text))

    def _extract_text(self, data: bytes) -> str:
        pdf = pdfium.PdfDocument(data)
        try:
            pages = len(pdf)
            if pages > self._max_pages:  # fail closed BEFORE iterating a page-bomb (INV-4/7)
                raise ResourceLimitExceeded(f"PDF has {pages} pages, over the page budget")
            parts: list[str] = []
            total = 0
            for page in pdf:
                textpage = page.get_textpage()
                chunk = textpage.get_text_range()
                textpage.close()
                page.close()
                parts.append(chunk)
                total += len(chunk)
                if total > self._max_text_chars:  # a dense valid PDF must not explode segmentation
                    raise ResourceLimitExceeded("PDF text over the char budget")
            return "\n\n".join(parts)
        finally:
            pdf.close()
