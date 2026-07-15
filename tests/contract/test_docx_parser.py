"""The DOCX parser extracts paragraph/table text and fails closed otherwise (ADR-0006)."""

from __future__ import annotations

import io
import zipfile

import pytest
from docx import Document
from docx.oxml.parser import parse_xml

from ghirbal.adapters.outbound.parsing.docx import DocxDocumentParser
from ghirbal.domain.errors import ExtractionError, ResourceLimitExceeded, UnsupportedFormat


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


def test_high_ratio_zip_bomb_fails_closed() -> None:
    # Tiny compressed, huge inflated — must be rejected before python-docx inflates it (INV-7).
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"A" * 6_000_000)  # ratio >> 200
    with pytest.raises(ResourceLimitExceeded):
        DocxDocumentParser().parse(buffer.getvalue(), "bomb.docx")


def test_too_many_zip_entries_fails_closed() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for i in range(2_001):
            archive.writestr(f"e{i}.txt", b"x")
    with pytest.raises(ResourceLimitExceeded):
        DocxDocumentParser().parse(buffer.getvalue(), "many.docx")


def test_text_ceiling_fails_closed() -> None:
    data = _make_docx(["Python developer with lots of experience."])
    with pytest.raises(ResourceLimitExceeded):
        DocxDocumentParser(max_text_chars=10).parse(data, "cv.docx")


def test_parser_does_not_resolve_xml_entities() -> None:
    # Pin python-docx's entity-safe parser: a DOCX internal entity must NOT expand (XXE /
    # billion-laughs). A dependency bump that re-enables entity resolution fails HERE (INV-1/7).
    element = parse_xml(b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x "EXPANDED">]><r>&x;</r>')
    assert "EXPANDED" not in (element.text or "")
