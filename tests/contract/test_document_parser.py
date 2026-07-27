"""Contract suite for the DocumentParser port — every parser must pass it (R-ARCH-4).

Runs the port's behavioral invariants against the FAKE, the in-process text parser, the real
PyMuPDF/python-docx parsers, and the subprocess- and registry-WRAPPED variants that composition
actually deploys — all on tiny fixtures built in-memory (no committed binaries, no model, no
network). Substitutability (LSP) is thereby enforced BEHAVIORALLY, not only by Protocol shape: a
real adapter that returns empty/duplicate-id blocks, forgets to stamp its extractor, or raises a
raw error on an unsupported file fails HERE, not merely in its own bespoke suite (INV-3/4/6/9).
"""

from __future__ import annotations

import io
from dataclasses import dataclass

import docx
import pymupdf
import pytest
from docx import Document
from fpdf import FPDF

from ghirbal.adapters.outbound.parsing.docx import DocxDocumentParser
from ghirbal.adapters.outbound.parsing.fake import FakeDocumentParser
from ghirbal.adapters.outbound.parsing.pdf import PdfDocumentParser
from ghirbal.adapters.outbound.parsing.registry import RegistryDocumentParser
from ghirbal.adapters.outbound.parsing.subprocess_parser import SubprocessDocumentParser
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.application.ports.document import DocumentParser
from ghirbal.domain.cv import Block
from ghirbal.domain.errors import UnsupportedFormat
from ghirbal.domain.value_objects import BlockId


def _make_pdf(text: str) -> bytes:
    # Build a one-page text-layer PDF in memory, exactly as the bespoke pdf suite does.
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("helvetica", size=12)
    pdf.multi_cell(0, 10, text)
    return bytes(pdf.output())


def _make_docx(paragraphs: list[str]) -> bytes:
    document = Document()
    for para in paragraphs:
        document.add_paragraph(para)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


@dataclass(frozen=True)
class _Case:
    """A parser, a minimal VALID document for its own format, and the extractor it must stamp."""

    parser: DocumentParser
    data: bytes
    filename: str
    extractor: str


def _cases() -> list[_Case]:
    # One valid document per adapter, INCLUDING the subprocess- and registry-wrapped forms that
    # composition.py actually wires — so the port contract binds every implementation, not only the
    # two that trivially satisfy it. The extractor each must stamp is the provenance bar (INV-6):
    # the fake honestly reports the "unknown" default (a canned double stamps nothing), the real
    # adapters their own identity, and a wrapper passes its inner parser's stamp straight through.
    text_bytes = b"Python developer, six years.\n\nLed a team of five."
    return [
        _Case(FakeDocumentParser((Block(BlockId("B1"), "hello"),)), b"", "cv.txt", "unknown"),
        _Case(TextDocumentParser(), text_bytes, "cv.txt", "text/1"),
        _Case(
            PdfDocumentParser(),
            _make_pdf("Python developer, six years.\n\nLed a team of five."),
            "cv.pdf",
            f"pymupdf/{pymupdf.__version__}",
        ),
        _Case(
            DocxDocumentParser(),
            _make_docx(["Python developer, six years.", "Led a team of five."]),
            "cv.docx",
            f"python-docx/{docx.__version__}",
        ),
        _Case(
            SubprocessDocumentParser(TextDocumentParser(), timeout_seconds=5.0),
            text_bytes,
            "cv.txt",
            "text/1",  # the wrapper marshals the inner parser's ParseResult back unchanged
        ),
        _Case(
            RegistryDocumentParser({".txt": TextDocumentParser()}),
            text_bytes,
            "cv.txt",
            "text/1",  # the registry delegates to the routed parser and stamps its extractor
        ),
    ]


@pytest.fixture(params=_cases(), ids=lambda c: type(c.parser).__name__)
def case(request: pytest.FixtureRequest) -> _Case:
    return request.param


def test_parse_returns_nonempty_blocks_with_ids(case: _Case) -> None:
    result = case.parser.parse(case.data, case.filename)
    assert len(result.blocks) >= 1
    assert all(isinstance(b, Block) and b.id and b.text for b in result.blocks)
    ids = [b.id for b in result.blocks]
    assert len(set(ids)) == len(ids)  # evidence anchors must be unambiguous (INV-3)


def test_parse_stamps_the_extractor(case: _Case) -> None:
    # Every ParseResult carries the extractor identity that produced it (INV-6); a real adapter
    # that forgets to stamp (leaving the "unknown" default) fails the port contract right here.
    assert case.parser.parse(case.data, case.filename).extractor == case.extractor


# The FAKE is a canned test double with no input validation, so it is deliberately absent below:
# this taxonomy binds the REAL parsers, each of which must reject an unsupported extension with the
# SAME typed error — never a raw exception, never a silent empty result (INV-4/9). The subprocess
# variant also proves the typed error survives the process boundary the wrapper marshals across.
_REJECTING: list[tuple[DocumentParser, str]] = [
    (TextDocumentParser(), "cv.exe"),
    (PdfDocumentParser(), "cv.txt"),
    (DocxDocumentParser(), "cv.txt"),
    (SubprocessDocumentParser(TextDocumentParser(), timeout_seconds=5.0), "cv.exe"),
    (RegistryDocumentParser({".txt": TextDocumentParser()}), "cv.exe"),
]


@pytest.mark.parametrize(
    ("parser", "filename"), _REJECTING, ids=[type(p).__name__ for p, _ in _REJECTING]
)
def test_unsupported_extension_is_a_typed_error(parser: DocumentParser, filename: str) -> None:
    with pytest.raises(UnsupportedFormat):
        parser.parse(b"anything", filename)
