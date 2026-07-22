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


def test_oversized_page_pdf_still_parses_without_oom() -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=20000, height=20000)
    page.insert_text((72, 100), "Ahmad Ali Python developer six years", fontsize=11)
    data = doc.tobytes()
    doc.close()
    result = PdfDocumentParser().parse(data, "cv.pdf")  # must not OOM / hang
    assert "Ahmad Ali" in " ".join(b.text for b in result.blocks)
