"""The PDF parser extracts a text layer and fails closed on a scan (ADR-0012/0006)."""

from __future__ import annotations

import pymupdf
import pytest
from fpdf import FPDF

from ghirbal.adapters.outbound.parsing.pdf import PdfDocumentParser
from ghirbal.domain.errors import ExtractionError, ResourceLimitExceeded, UnsupportedFormat


def _make_pdf(text: str) -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("helvetica", size=12)
    if text:
        pdf.multi_cell(0, 10, text)
    return bytes(pdf.output())


def test_pdf_text_layer_is_extracted() -> None:
    data = _make_pdf("Python developer, six years.\n\nLed a team of five.")
    result = PdfDocumentParser().parse(data, "cv.pdf")
    blocks = result.blocks
    joined = " ".join(b.text for b in blocks)
    assert "Python developer" in joined
    assert "Led a team" in joined
    assert result.extractor == f"pymupdf/{pymupdf.__version__}"


def test_pdf_without_text_fails_closed() -> None:
    with pytest.raises(ExtractionError):
        PdfDocumentParser().parse(_make_pdf(""), "cv.pdf")


def test_corrupt_pdf_fails_closed() -> None:
    with pytest.raises(ExtractionError):
        PdfDocumentParser().parse(b"%PDF-1.7 not really a pdf", "cv.pdf")


def test_non_pdf_extension_rejected() -> None:
    with pytest.raises(UnsupportedFormat):
        PdfDocumentParser().parse(b"x", "cv.txt")


def test_page_bomb_fails_closed() -> None:
    # Many small pages pass the byte budget but must be capped before iterating (INV-7).
    pdf = FPDF()
    for _ in range(201):
        pdf.add_page()
    with pytest.raises(ResourceLimitExceeded):
        PdfDocumentParser().parse(bytes(pdf.output()), "cv.pdf")


def test_text_ceiling_fails_closed() -> None:
    # A dense but valid PDF must not explode segmentation — the text ceiling caps it (INV-7).
    data = _make_pdf("Python developer with lots of experience.")
    with pytest.raises(ResourceLimitExceeded):
        PdfDocumentParser(max_text_chars=10).parse(data, "cv.pdf")


def _raiser(exc: Exception):
    def _f(_data: bytes) -> tuple[str, bool]:
        raise exc

    return _f


def test_a_non_filedata_library_fault_becomes_a_clean_extraction_error(monkeypatch) -> None:
    # INV-9: parse() promises ANY library fault -> a clean ExtractionError, but it caught only
    # FileDataError. A MuPDF FzError is a bare Exception (not RuntimeError), so parse crashed.
    class FakeFzError(Exception):  # shaped like pymupdf.mupdf.FzErrorBase: a bare Exception
        pass

    parser = PdfDocumentParser()
    monkeypatch.setattr(parser, "_read", _raiser(FakeFzError("simulated MuPDF fault")))
    with pytest.raises(ExtractionError):
        parser.parse(_make_pdf("x"), "cv.pdf")


def test_a_domain_error_is_never_masked_as_extraction_error(monkeypatch) -> None:
    # The wrap must NOT swallow our own budget errors -- they carry the real reason (never mask).
    parser = PdfDocumentParser()
    monkeypatch.setattr(parser, "_read", _raiser(ResourceLimitExceeded("budget")))
    with pytest.raises(ResourceLimitExceeded):
        parser.parse(_make_pdf("x"), "cv.pdf")


def test_oversized_page_is_bounded_not_rasterised() -> None:
    # An ~800-byte PDF can declare a 20000x20000 page -> a 400M-pixel pixmap at 72dpi (a bomb).
    # _sample must skip it; a normal page still samples.
    doc = pymupdf.open()
    huge = doc.new_page(width=20000, height=20000)
    assert PdfDocumentParser()._sample(huge) is None
    normal = doc.new_page()  # Letter
    assert PdfDocumentParser()._sample(normal) is not None
    doc.close()


def _pages_pdf(count: int) -> bytes:
    doc = pymupdf.open()
    for index in range(count):
        page = doc.new_page()
        page.insert_text((72, 90), f"PAGE{index} Ahmed Ali Engineer, Dubai UAE", fontsize=11)
        page.insert_text((72, 300), f"PAGE{index} led a team of five " * 6, fontsize=9)
    data = doc.tobytes()
    doc.close()
    return data


@pytest.mark.parametrize("fraction", [0.45, 0.55, 0.7, 0.85])
def test_a_damaged_pdf_fails_closed_instead_of_scoring_the_fragment(fraction: float) -> None:
    # MuPDF SILENTLY rebuilds a broken xref: a 3-page CV truncated to 55% opened with page_count=3,
    # yielded ONE page of text and raised nothing -- a silent partial CV, so the candidate's proven
    # must-have on page 3 comes back "unsupported" instead of unassessable. Weak extraction is a
    # review row, never a confident lower coverage % (INV-4/5).
    full = _pages_pdf(3)
    damaged = full[: int(len(full) * fraction)]
    with pytest.raises(ExtractionError, match="damaged"):
        PdfDocumentParser().parse(damaged, "cv.pdf")


def _with_image_page(text_pages: int) -> bytes:
    doc = pymupdf.open()
    for _ in range(text_pages):
        doc.new_page().insert_text((72, 90), "Ahmed Ali - Python developer", fontsize=11)
    scan = doc.new_page()
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 80))
    pix.set_rect(pix.irect, (235, 235, 235))
    scan.insert_image(scan.rect, pixmap=pix)  # an appended scanned certificate / ID page
    data = doc.tobytes()
    doc.close()
    return data


def test_a_typed_page_plus_a_scanned_page_fails_closed() -> None:
    # The Gulf CV shape: a typed CV with a scanned certificate appended. It parsed as a WHOLE CV
    # (2 pages in, 1 block out, nothing raised), so a requirement proven only on the scan scored
    # 0.0 in the denominator and review_reasons said "must_have_gap" (INV-4/5).
    with pytest.raises(ExtractionError, match="no text layer"):
        PdfDocumentParser().parse(_with_image_page(1), "cv.pdf")


def test_an_all_scan_pdf_still_reports_the_scan_cause() -> None:
    # The control: a document that is scans ALL the way through is not PARTLY read, so it must keep
    # the honest "scanned PDF not yet supported" cause rather than borrow the partial-read one.
    with pytest.raises(ExtractionError, match="scanned PDF"):
        PdfDocumentParser().parse(_with_image_page(0), "cv.pdf")


def test_a_trailing_blank_page_is_not_a_partial_read() -> None:
    # The precision guard: Word routinely exports a trailing EMPTY page. It carries no text and no
    # image, so nothing was lost and a review row would be a false alarm.
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 90), "Ahmed Ali - Python developer", fontsize=11)
    doc.new_page()
    data = doc.tobytes()
    doc.close()
    assert "Python developer" in " ".join(
        b.text for b in PdfDocumentParser().parse(data, "cv.pdf").blocks
    )


def test_oversized_page_pdf_still_parses_without_oom() -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=20000, height=20000)
    page.insert_text((72, 100), "Ahmad Ali Python developer six years", fontsize=11)
    data = doc.tobytes()
    doc.close()
    result = PdfDocumentParser().parse(data, "cv.pdf")  # must not OOM / hang
    assert "Ahmad Ali" in " ".join(b.text for b in result.blocks)
