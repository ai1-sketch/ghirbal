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
review (INV-4/5: a flag, never a reject).

Two rules keep the detector honest about WHAT it inspected (red-team): the background raster is the
SAME composite the text was extracted from (annotations included), and every character the model
will read must appear in the span walk -- a shortfall means the page could not be inspected, which
is UNKNOWN, never "clean" (INV-4). A partly-read document is the same UNKNOWN: a repaired (damaged)
file, a password-protected one, or a page carrying ink but no text beside pages that have text,
fails closed to a review row rather than scoring the fragment that survived. That ledger is the
port's ``ExtractionAccounting``, not this adapter's private arithmetic, and the page dimension is
MEASURED from the rendered page -- asking a resource dict which mechanisms painted it named exactly
one of them and missed vector ink entirely (audit C03).

CEILING (ADR-0026): the paint check asks "did ANYTHING paint the glyphs?" and measures it from the
composited raster, which cannot separate one span's ink from another's. It catches a cover, an
/SMask'd payload or a blank glyph ALONE in its span box; it does NOT catch a cover carrying a decoy
mark inside the box, a masked payload parked over an existing visible line, or a
patterned/photographic cover -- all three leave real ink in the box. Closing that class needs
graphics-state tracking through the content stream, which this adapter deliberately does not do.
"""
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false, reportMissingParameterType=false
# ^ PyMuPDF (a MuPDF C-binding) ships no type stubs; its use is confined to this adapter.

from __future__ import annotations

from typing import Any, cast

import pymupdf

from ghirbal.application.ports.document import ExtractionAccounting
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
# Smallest share of a span's GLYPH area that real ink covers. The share of the box that is not its
# dominant colour is what was actually painted there; dividing by the box's non-whitespace fraction
# turns it into "how much of the room the glyphs occupy did anything paint at all". Measured at the
# 72dpi sample: real glyphs never fell below 6.25% (a lone "." at 4-11pt, padded with up to five
# spaces either side -- the sparsest span we could construct), while an opaque cover, an /SMask'd
# payload and a blank Type3 glyph all measure 0.0. 3% keeps a 2x margin under the sparsest real
# glyph and still flags a cover "revived" by a decoy mark inside the box (measured 0.31% for a 2pt
# dot -- the evasion that defeats a plain "the whole box is one flat colour" test).
_MIN_GLYPH_INK = 0.03
_BG_SAMPLE_DPI = 72  # one small raster per page, only to sample what is behind each span
# The ink test needs to see THAT something is painted, not what: ~7k pixels for A4 is enough for any
# mark a human could read and cheap enough to run on every page that yielded no text.
_INK_SAMPLE_DPI = 24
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


def _nonspace(text: str) -> int:
    """Characters that carry meaning. The two projections of a page differ only in WHITESPACE
    (measured: identical on plain, Arabic, multi-column and annotated pages), so counting non-space
    characters compares like with like without false-flagging ordinary layout."""
    return len("".join(text.split()))


def _local_paint(pix: Any, bbox: Any, page_rect: Any) -> tuple[float, tuple[int, int, int]] | None:
    """What is actually painted under ``bbox``: the dominant colour (what a human sees behind the
    text) AND the share of the box it covers — a share of 1.0 means the box is one flat colour."""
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
    return (float(top[0]), (raw[0], raw[1], raw[2])) if len(raw) >= _RGB else None


def _is_hidden(span: dict[str, Any], pix: Any, page: Any) -> bool:
    """Is this span painted so a human cannot read it? Cheap structural checks first.

    Ink that is not this span's own still counts as ink here — the sample is the final composited
    render, so a patterned cover, or a decoy mark inside the box, keeps the span looking painted.
    That is a documented ceiling (see the module docstring and ADR-0026).
    """
    text = span.get("text", "")
    if not text.strip():
        return False  # an empty span hides nothing
    page_rect = page.rect
    # get_text() reports span boxes in the UNROTATED page space while the sample renders the page
    # as a human sees it, so on a /Rotate 90|180|270 page -- what every phone-scan app and Acrobat's
    # "Rotate + Save" emits -- the raw box lands on blank paper and EVERY span of an ordinary CV
    # measured as hidden (red-team). rotation_matrix puts the box in the raster's own space; it is
    # the identity when rotation is 0, so an upright page is untouched.
    bbox = pymupdf.Rect(span.get("bbox")) * page.rotation_matrix
    if float(span.get("size", 12.0)) < _MIN_VISIBLE_PT or not bbox.intersects(page_rect):
        return True  # 0pt/1pt keyword stuffing, or painted off the page entirely
    if pix is None:
        return True  # unsamplable (too big) -> flag; never vouch clean (fail closed)
    paint = _local_paint(pix, bbox, page_rect)
    if paint is None:
        return True  # couldn't sample what's behind the span -> flag; fail closed like the rest
    share, background = paint
    if (1.0 - share) * len(text) / _nonspace(text) < _MIN_GLYPH_INK:
        # MEASURED ink beats DECLARED ink: too little of the glyphs' own area was painted for this
        # text to be there at all. A soft mask (/SMask), a blank Type3 glyph and an opaque cover box
        # all declare ordinary opaque ink on a contrasting ground, so the formula below cannot see
        # them; the raster can (red-team). Normalising by the box's non-whitespace fraction is what
        # keeps a padded "   .   " span (measured 8.1%) apart from a covered payload (0.0-0.31%).
        return True
    # EFFECTIVE contrast = the ink's colour-distance from what is behind it, SCALED BY its opacity.
    # alpha 0 (render mode 3/7, or a transparent fill) -> 0 -> hidden; a faint 1/255 fill -> ~0 ->
    # hidden; same-colour-as-background -> distance 0 -> hidden; solid ink on a contrasting ground
    # stays well above the threshold. One formula covers the invisible-paint vectors at once.
    alpha = int(span.get("alpha", 255))
    return _distance(_span_rgb(span), background) * alpha // 255 < _MIN_CONTRAST


def _page_carries_ink(page: Any) -> int:
    """1 if a page with NO text layer still carries content we did not read.

    MEASURED, never enumerated. The old test asked the page's image RESOURCE dict, which names ONE
    paint mechanism: a page whose ink is VECTOR — text a designer tool flattened to outlines
    (Canva/Illustrator/InDesign "Create Outlines"), a drawn banner, a skills infographic — listed
    zero images, so a 25%-inked page of the candidate's CV was scored as an ordinary trailing blank
    (audit C03). Rasterising the page tiny and asking "is every pixel the same?" is total over every
    mechanism at once — raster, vector, Form XObject, annotation appearance — instead of one of
    them, and it is the same question a human answers by looking at the page. A page with nothing on
    it is an ordinary blank page (Word emits them) and loses nothing. ``get_drawings()`` is still
    never called: it materialises every vector op and is an op-count bomb on a decorated page.
    """
    rect = page.rect
    if rect.width * rect.height * (_INK_SAMPLE_DPI / 72.0) ** 2 > _MAX_SAMPLE_PIXELS:
        return 1  # too big to raster: we cannot say it is blank, so it is unread (INV-4)
    try:
        return 0 if page.get_pixmap(dpi=_INK_SAMPLE_DPI).is_unicolor else 1
    except (ValueError, RuntimeError):
        return 1  # cannot tell what is on the page -> count it as unread (fail closed, INV-4)


class PdfDocumentParser:
    SUPPORTED_SUFFIXES: frozenset[str] = frozenset({".pdf"})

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
        if not filename.lower().endswith(tuple(self.SUPPORTED_SUFFIXES)):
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
            typed = 0
            inked = 0
            inspected = 0
            # An encrypted PDF OPENS, reports a plausible page_count, and only raises once a page is
            # touched -- so without this the recruiter is told the file is corrupt when the
            # candidate need only resend it unlocked. The outcome was already fail-closed; the CAUSE
            # was wrong, and a cause the reader cannot act on is its own defect (INV-4).
            protected = bool(doc.needs_pass)
            for page in doc if not protected else ():
                chunk = cast(str, page.get_text("text"))
                parts.append(chunk)
                total += len(chunk)
                if total > self._max_text_chars:  # a dense valid PDF must not explode segmentation
                    raise ResourceLimitExceeded("PDF text over the char budget")
                # Hand the detector the EXACT text the model will read, so it can prove it inspected
                # all of it (and so the page is extracted once, not twice).
                page_hidden, page_inspected = self._page_hides_text(page, chunk)
                hidden = hidden or page_hidden
                inspected += page_inspected
                typed += 1 if chunk.strip() else 0
                inked += 1 if chunk.strip() else _page_carries_ink(page)
            accounting = ExtractionAccounting(
                source="pdf",
                unit="pages",
                units_total=len(parts),
                units_with_content=typed,
                units_with_ink=inked,
                # A PDF has no character-level oracle -- the text layer IS the only statement of
                # what typed text the file holds -- so PAGES are this format's yardstick and the
                # character dimension is deliberately a no-op here (see the port's docstring).
                chars_extracted=sum(_nonspace(part) for part in parts),
                chars_present=sum(_nonspace(part) for part in parts),
                chars_inspected=inspected,
                repaired=doc.is_repaired,
                protected=protected,
            )
            accounting.verify()
            return "\n\n".join(parts), hidden or accounting.inspection_incomplete
        finally:
            doc.close()

    def _page_hides_text(self, page: Any, text: str) -> tuple[bool, int]:
        """(does this page paint text no human can read, how much of it we could inspect).

        Reads the TEXT spans only (never ``get_bboxlog``, which materialises every drawing op and is
        a cheap op-count bomb on a vector-fill page). Each span carries ``alpha`` -- 0 for the
        invisible render modes 3 and 7 and for a 0-alpha fill -- so one span-level check covers all
        of them; the render-mode string is not needed. An OCR text layer IS flagged (its content is
        unverifiable without re-OCRing the scan) and sent to human review, never suppressed:
        suppressing it would blind the >90% hidden-content attack for the price of one image. A
        precise OCR-match check waits on vision support (INV-4/5 flag-not-reject; ADR-0026).

        ``text`` is what the MODEL will read; the count returned beside the verdict is how much of
        it carried a span to judge. The span walk and ``get_text("text")`` are two projections of
        one page and they can disagree: degenerate glyph geometry (``0 Tz``, a zero-box Type3 font)
        yields blocks with no lines at all, so characters reach the model with NO span for the
        detector to judge (measured: 28 span chars vs 167 text chars). Text we could not inspect is
        UNKNOWN, not clean, so the caller's ledger turns that shortfall into the flag (INV-4) --
        which also covers the no-spans-but-text case, where a bare False would certify a page blind.
        """
        try:
            spans = [
                span
                for block in page.get_text("dict").get("blocks", [])
                for line in block.get("lines", [])
                for span in line.get("spans", [])
            ]
            inspected = sum(_nonspace(span.get("text", "")) for span in spans)
            if not spans:
                return False, inspected  # no span on the page (an image-only scan) -> nothing to
                # judge here; whether TEXT nonetheless reached the model is the ledger's question
            pix = self._sample(page)  # None if the page is too big to raster -> _is_hidden flags it
            return any(_is_hidden(span, pix, page) for span in spans), inspected
        except Exception:  # noqa: BLE001 -- a detector fault must not certify a page clean; flag it
            return True, 0

    def _sample(self, page: Any) -> Any:
        rect = page.rect
        # points^2 -> pixels^2 at the sample dpi (== 1x while dpi is 72, but stays honest if bumped)
        if rect.width * rect.height * (_BG_SAMPLE_DPI / 72.0) ** 2 > _MAX_SAMPLE_PIXELS:
            return None  # oversized page: caller flags for review, no huge pixmap
        try:
            # annots=True is LOAD-BEARING: page.get_text() includes annotation text, so a FreeText
            # annotation's payload IS scored. Rendering the sample WITHOUT annotations sampled the
            # bare page behind it, and black-text-on-a-black-annotation-fill measured as maximum
            # contrast -- a three-line, tool-creatable full bypass (red-team). What the model reads
            # and what the visibility check inspects must be the SAME composite (INV-4).
            return page.get_pixmap(dpi=_BG_SAMPLE_DPI, annots=True)
        except (ValueError, RuntimeError):
            return None
