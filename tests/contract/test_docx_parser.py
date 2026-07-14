"""The DOCX parser extracts paragraph/table text and fails closed otherwise (ADR-0006)."""

from __future__ import annotations

import io

import pytest
from docx import Document

from ghirbal.adapters.outbound.parsing.docx import DocxDocumentParser
from ghirbal.domain.errors import ExtractionError, UnsupportedFormat


def _make_docx(paragraphs: list[str]) -> bytes:
    document = Document()
    for para in paragraphs:
        document.add_paragraph(para)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def test_docx_paragraphs_extracted() -> None:
    data = _make_docx(["Python developer, six years.", "Led a team of five."])
    blocks = DocxDocumentParser().parse(data, "cv.docx").blocks
    joined = " ".join(b.text for b in blocks)
    assert "Python developer" in joined
    assert "Led a team" in joined


def test_empty_docx_fails_closed() -> None:
    with pytest.raises(ExtractionError):
        DocxDocumentParser().parse(_make_docx([]), "cv.docx")


def test_corrupt_docx_fails_closed() -> None:
    with pytest.raises(ExtractionError):
        DocxDocumentParser().parse(b"not a docx", "cv.docx")


def test_non_docx_extension_rejected() -> None:
    with pytest.raises(UnsupportedFormat):
        DocxDocumentParser().parse(b"x", "cv.pdf")
