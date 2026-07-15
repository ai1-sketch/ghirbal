"""The PDF parser extracts a text layer and fails closed on a scan (ADR-0012/0006)."""

from __future__ import annotations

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
    blocks = PdfDocumentParser().parse(data, "cv.pdf").blocks
    joined = " ".join(b.text for b in blocks)
    assert "Python developer" in joined
    assert "Led a team" in joined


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
