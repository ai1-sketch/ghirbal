"""PDF parser adapter (PyMuPDF) — a sibling of the text parser (ADR-0012, ADR-0026).

Text-layer extraction only. A PDF with no text is treated as a scan and fails closed (ADR-0006).
Input is hostile (INV-9): a byte budget, and any library error becomes a clean ExtractionError.
All PyMuPDF use is isolated here (R-ARCH-1).

It ALSO detects text a human CANNOT SEE. This matters more than it sounds: the measured real-world
attack on CV screeners is NOT "ignore the rubric" — a study of 196,682 real resumes found ~1% carry
hidden prompts and **>90% of those are hidden CONTENT** (fake skills/experience), not instructions.
Text-level sanitization is blind to it by definition: the characters are perfectly ordinary; only
their PAINTING is invisible. So we compare what the extractor reads against what is actually drawn —
tiny fonts, text painted in its own background colour, text off the page, and the "invisible" render
mode — and flag the CV for human review (INV-4/5: a flag, never a reject).
"""
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false, reportMissingParameterType=false
# ^ PyMuPDF (a MuPDF C-binding) ships no type stubs; its use is confined to this adapter.

from __future__ import annotations

from typing import Any, cast

import pymupdf

from ghirbal.domain.cv import ParseResult, input_injection_suspected, segment_blocks
from ghirbal.domain.errors import ExtractionError, ResourceLimitExceeded, UnsupportedFormat
from ghirbal.domain.limits import MAX_CV_BYTES, MAX_CV_TEXT_CHARS

_MAX_PAGES = 200  # a real CV is a handful of pages; bound a page-bomb PDF (INV-7, R-SEC-2)

# Below this, text is unreadable at any sane zoom — the classic "0pt/1pt" keyword stuffing. Real CV
# body text is 8-12pt and even fine print stays >=5pt, so 4 leaves a wide safety margin.
_MIN_VISIBLE_PT = 4.0
# Text whose colour is this close to the paint UNDER it is invisible. Compared against the span's
# own LOCAL background, NOT "near white": a designer CV with a dark sidebar and white text is
# legitimate, so "white" is never the test — "same as whatever is behind it" is.
_MIN_CONTRAST = 24  # summed RGB distance, 0..765; ~10% of one channel
_BG_SAMPLE_DPI = 72  # one small raster per page, only to sample what is behind each span
_RGB = 3


def _span_rgb(span: dict[str, Any]) -> tuple[int, int, int]:
    c = int(span.get("color", 0))
    return ((c >> 16) & 0xFF, (c >> 8) & 0xFF, c & 0xFF)


def _distance(a: tuple[int, int, int], b: tuple[int, int, int]) -> int:
    return sum(abs(x - y) for x, y in zip(a, b, strict=True))


def _local_background(pix: Any, bbox: Any, page_rect: Any) -> tuple[int, int, int] | None:
    """The dominant colour actually painted under ``bbox`` — what a human sees behind the text."""
    clip = pymupdf.Rect(bbox) & page_rect  # a span may overhang; clip to what exists
    if clip.is_empty or clip.is_infinite:
        return None
    scale = pix.width / page_rect.width if page_rect.width else 1
    box = pymupdf.IRect(pymupdf.Rect(clip) * pymupdf.Matrix(scale, scale))
    try:
        top = pix.color_topusage(clip=box)  # (ratio, colour-bytes)
    except (ValueError, RuntimeError):
        return None
    if not top:
        return None
    raw = top[-1]
    return (raw[0], raw[1], raw[2]) if len(raw) >= _RGB else None


def _is_hidden(span: dict[str, Any], pix: Any, page_rect: Any) -> bool:
    """Is this span painted so a human cannot read it? Cheap structural checks first."""
    if not span.get("text", "").strip():
        return False  # an empty span hides nothing
    if float(span.get("size", 12.0)) < _MIN_VISIBLE_PT:
        return True  # 0pt/1pt keyword stuffing
    bbox = pymupdf.Rect(span.get("bbox"))
    if not bbox.intersects(page_rect):
        return True  # painted off the page entirely
    if pix is None:
        return False
    background = _local_background(pix, bbox, page_rect)
    return background is not None and _distance(_span_rgb(span), background) < _MIN_CONTRAST


class PdfDocumentParser:
    def __init__(
        self,
        max_bytes: int = MAX_CV_BYTES,
        *,
        max_pages: int = _MAX_PAGES,
        max_text_chars: int = MAX_CV_TEXT_CHARS,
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
            text, hidden = self._read(data)
        except pymupdf.FileDataError as exc:
            raise ExtractionError(f"{filename}: could not read PDF") from exc
        blocks = segment_blocks(text)
        if not blocks:
            raise ExtractionError(f"{filename}: no text extracted (scanned PDF not yet supported)")
        return ParseResult(blocks, hidden or input_injection_suspected(text))

    def _read(self, data: bytes) -> tuple[str, bool]:
        doc = pymupdf.open(stream=data, filetype="pdf")
        try:
            if (
                doc.page_count > self._max_pages
            ):  # fail closed BEFORE iterating a page-bomb (INV-4/7)
                raise ResourceLimitExceeded(f"PDF has {doc.page_count} pages, over the page budget")
            parts: list[str] = []
            hidden = False
            total = 0
            for page in doc:
                chunk = cast(str, page.get_text("text"))
                parts.append(chunk)
                total += len(chunk)
                if total > self._max_text_chars:  # a dense valid PDF must not explode segmentation
                    raise ResourceLimitExceeded("PDF text over the char budget")
                hidden = hidden or self._page_hides_text(page)
            return "\n\n".join(parts), hidden
        finally:
            doc.close()

    def _page_hides_text(self, page: Any) -> bool:
        """True if this page paints text no human can read (best-effort; never raises)."""
        try:
            if any(item[0] == "ignore-text" for item in page.get_bboxlog()):
                return True  # PDF render mode 3: drawn as invisible on purpose
            spans = [
                span
                for block in page.get_text("dict").get("blocks", [])
                for line in block.get("lines", [])
                for span in line.get("spans", [])
            ]
            if not spans:
                return False
            pix = self._sample(page)
            return any(_is_hidden(span, pix, page.rect) for span in spans)
        except (ValueError, RuntimeError, TypeError, KeyError, IndexError):
            return False  # detection is an ADDED signal; it must never break extraction

    def _sample(self, page: Any) -> Any:
        try:
            return page.get_pixmap(dpi=_BG_SAMPLE_DPI, annots=False)
        except (ValueError, RuntimeError):
            return None
