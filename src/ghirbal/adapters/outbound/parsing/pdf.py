"""PDF parser adapter (PyMuPDF) — a sibling of the text parser (ADR-0012, ADR-0026).

Text-layer extraction only. A PDF with no text is treated as a scan and fails closed (ADR-0006).
Input is hostile (INV-9): a byte budget, and any library error becomes a clean ExtractionError.
All PyMuPDF use is isolated here (R-ARCH-1).

It ALSO detects text a human CANNOT SEE. This matters more than it sounds: the measured real-world
attack on CV screeners is NOT "ignore the rubric" — a study of 196,682 real resumes found ~1% carry
hidden prompts and **>90% of those are hidden CONTENT** (fake skills/experience), not instructions.
Text-level sanitization is blind to it by definition: the characters are perfectly ordinary; only
their PAINTING is invisible. So we measure a span's EFFECTIVE contrast against what is drawn behind
it (colour distance x its opacity) plus tiny-font and off-page checks, and flag the CV for human
review (INV-4/5: a flag, never a reject). CEILING (ADR-0026): this catches invisibly-PAINTED text,
NOT text OCCLUDED by a later opaque cover box/image -- the render sample reads the cover as the
background; closing that needs a render-diff detector, which false-flags sparse legit glyphs.
"""
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false, reportMissingParameterType=false
# ^ PyMuPDF (a MuPDF C-binding) ships no type stubs; its use is confined to this adapter.

from __future__ import annotations

from typing import Any, cast

import pymupdf

from ghirbal.domain.cv import ParseResult, segment_blocks
from ghirbal.domain.errors import (
    ExtractionError,
    GhirbalError,
    ResourceLimitExceeded,
    UnsupportedFormat,
)
from ghirbal.domain.limits import MAX_CV_BYTES, MAX_CV_TEXT_CHARS
from ghirbal.domain.untrusted_text import input_injection_suspected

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
# Bound the bg-sample raster (~120 MB): a ~KB PDF can declare a MediaBox that would rasterise to
# gigabytes. Far above any real CV page (an A4 is ~0.5 M px); a page over it fails CLOSED to review.
_MAX_SAMPLE_PIXELS = 40_000_000
_EXTRACTOR = f"pymupdf/{pymupdf.__version__}"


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
    """Is this span painted so a human cannot read it? Cheap structural checks first.

    Does NOT model an opaque object drawn OVER the text (occlusion): the background sample is the
    final composited render, so a cover reads as the "background" and the span looks visible. That
    is a documented ceiling (see the module docstring and ADR-0026), not caught here.
    """
    if not span.get("text", "").strip():
        return False  # an empty span hides nothing
    if float(span.get("size", 12.0)) < _MIN_VISIBLE_PT:
        return True  # 0pt/1pt keyword stuffing
    bbox = pymupdf.Rect(span.get("bbox"))
    if not bbox.intersects(page_rect):
        return True  # painted off the page entirely
    if pix is None:
        return True  # unsamplable (too big) -> flag; never vouch clean (fail closed)
    background = _local_background(pix, bbox, page_rect)
    if background is None:
        return True  # couldn't sample what's behind the span -> flag; fail closed like the rest
    # EFFECTIVE contrast = the ink's colour-distance from what is behind it, SCALED BY its opacity.
    # alpha 0 (render mode 3/7, or a transparent fill) -> 0 -> hidden; a faint 1/255 fill -> ~0 ->
    # hidden; same-colour-as-background -> distance 0 -> hidden; solid ink on a contrasting ground
    # stays well above the threshold. One formula covers the invisible-paint vectors at once.
    alpha = int(span.get("alpha", 255))
    return _distance(_span_rgb(span), background) * alpha // 255 < _MIN_CONTRAST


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
        except GhirbalError:
            raise  # our own budget/format errors carry the real reason -- never mask them
        except Exception as exc:  # noqa: BLE001 -- INV-9: ANY PyMuPDF fault -> a clean ExtractionError
            raise ExtractionError(f"{filename}: could not read PDF") from exc
        blocks = segment_blocks(text)
        if not blocks:
            raise ExtractionError(f"{filename}: no text extracted (scanned PDF not yet supported)")
        return ParseResult(blocks, hidden or input_injection_suspected(text), _EXTRACTOR)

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
        """True if this page paints text no human can read (best-effort; fails CLOSED to review).

        Reads the TEXT spans only (never ``get_bboxlog``, which materialises every drawing op and is
        a cheap op-count bomb on a vector-fill page). Each span carries ``alpha`` -- 0 for the
        invisible render modes 3 and 7 and for a 0-alpha fill -- so one span-level check covers all
        of them; the render-mode string is not needed. An OCR text layer IS flagged (its content is
        unverifiable without re-OCRing the scan) and sent to human review, never suppressed:
        suppressing it would blind the >90% hidden-content attack for the price of one image. A
        precise OCR-match check waits on vision support (INV-4/5 flag-not-reject; ADR-0026).
        """
        try:
            spans = [
                span
                for block in page.get_text("dict").get("blocks", [])
                for line in block.get("lines", [])
                for span in line.get("spans", [])
            ]
            if not spans:
                return False
            pix = self._sample(page)  # None if the page is too big to raster -> _is_hidden flags it
            return any(_is_hidden(span, pix, page.rect) for span in spans)
        except Exception:  # noqa: BLE001 -- a detector fault must not certify a page clean; flag it
            return True

    def _sample(self, page: Any) -> Any:
        rect = page.rect
        # points^2 -> pixels^2 at the sample dpi (== 1x while dpi is 72, but stays honest if bumped)
        if rect.width * rect.height * (_BG_SAMPLE_DPI / 72.0) ** 2 > _MAX_SAMPLE_PIXELS:
            return None  # oversized page: caller flags for review, no huge pixmap
        try:
            return page.get_pixmap(dpi=_BG_SAMPLE_DPI, annots=False)
        except (ValueError, RuntimeError):
            return None
