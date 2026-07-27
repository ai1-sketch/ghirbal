"""Every parser files a completeness ledger, and the ledger is load-bearing (INV-4, audit C03).

The reported bugs were three different silent partial reads. The CLASS behind them was that each
adapter answered "did I read all of it?" privately, with a yardstick derived from the very walk it
was checking — so this suite does not test the three; it tests that the question is asked ONCE, in
the port, by EVERY adapter in the package, and that a shortfall actually fails closed.

Adapter number four is the case that matters: it is discovered here by walking the package, so it
cannot be wired without declaring the formats it owns, filing a ledger, and having that ledger
verified. The PDF half then enumerates the PAINT MECHANISMS a page object can carry, and checks the
cheap ink test against a full-resolution render — a mechanism nobody listed is covered by
construction, which is the difference between closing a class and patching an instance.
"""

from __future__ import annotations

import importlib
import inspect
import io
import pkgutil
from dataclasses import replace
from typing import Any

import pymupdf
import pytest
from docx import Document
from fpdf import FPDF

from ghirbal.adapters.outbound import parsing
from ghirbal.adapters.outbound.parsing.docx import DocxDocumentParser
from ghirbal.adapters.outbound.parsing.fake import FakeDocumentParser
from ghirbal.adapters.outbound.parsing.pdf import PdfDocumentParser, _page_carries_ink
from ghirbal.adapters.outbound.parsing.registry import RegistryDocumentParser
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.application.ports.document import ExtractionAccounting, RoutableParser
from ghirbal.domain.cv import Block
from ghirbal.domain.errors import ExtractionError, UnsupportedFormat
from ghirbal.domain.value_objects import BlockId


def _make_pdf(text: str) -> bytes:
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


def _parser_classes() -> list[tuple[str, type[Any]]]:
    """Every DocumentParser implementation in the package, found by WALKING it — so a new adapter
    joins this suite by existing, not by someone remembering to add it."""
    found: list[tuple[str, type[Any]]] = []
    for info in pkgutil.iter_modules(parsing.__path__):
        module = importlib.import_module(f"{parsing.__name__}.{info.name}")
        for name, obj in vars(module).items():
            if (
                inspect.isclass(obj)
                and obj.__module__ == module.__name__
                and callable(getattr(obj, "parse", None))
            ):
                found.append((f"{info.name}.{name}", obj))
    return sorted(found)


_PARSERS = _parser_classes()
# A FORMAT adapter owns extensions and reads a container; a WRAPPER (subprocess, registry) owns
# neither and answers with the parser it wraps, which is why it declares a property instead.
_FORMATS = [
    (name, cls)
    for name, cls in _PARSERS
    if isinstance(vars(cls).get("SUPPORTED_SUFFIXES"), frozenset)
    and vars(cls)["SUPPORTED_SUFFIXES"]
]
_FIXTURES: dict[str, tuple[RoutableParser, bytes, str]] = {
    "text.TextDocumentParser": (
        TextDocumentParser(),
        b"Ahmad Ali\n\nPython developer, six years.",
        "cv.txt",
    ),
    "pdf.PdfDocumentParser": (
        PdfDocumentParser(),
        _make_pdf("Ahmad Ali. Python developer, six years."),
        "cv.pdf",
    ),
    "docx.DocxDocumentParser": (
        DocxDocumentParser(),
        _make_docx(["Ahmad Ali", "Python developer, six years."]),
        "cv.docx",
    ),
}


def test_the_package_holds_the_parsers_this_suite_thinks_it_does() -> None:
    # Guards the guard: a discovery walk that silently finds nothing would make every table below
    # vacuously green, which is exactly the failure mode this whole suite exists to prevent.
    assert len(_PARSERS) >= 5
    assert len(_FORMATS) == 3


@pytest.mark.parametrize(("name", "cls"), _PARSERS, ids=[n for n, _c in _PARSERS])
def test_every_parser_declares_the_formats_it_owns(name: str, cls: type[Any]) -> None:
    # Extension knowledge belongs to the adapter that implements the format, not to a dict kept by
    # hand next to it (R-ARCH-5). Declared as a frozenset by an adapter, as a property by a wrapper.
    declared = vars(cls).get("SUPPORTED_SUFFIXES")
    assert isinstance(declared, frozenset | property), name


@pytest.mark.parametrize(("name", "cls"), _FORMATS, ids=[n for n, _c in _FORMATS])
def test_every_format_adapter_imports_the_shared_ledger(name: str, cls: type[Any]) -> None:
    # The structural half of the closure: an adapter that reads a container must use the PORT's
    # accounting, not grow a private one with its own enumeration and its own blind spot.
    module = importlib.import_module(cls.__module__)
    assert getattr(module, "ExtractionAccounting", None) is ExtractionAccounting, name


@pytest.mark.parametrize(("name", "cls"), _FORMATS, ids=[n for n, _c in _FORMATS])
def test_every_format_adapter_has_a_fixture_here(name: str, cls: type[Any]) -> None:
    # ... and the behavioural half cannot be skipped by adding an adapter without a sample document.
    assert name in _FIXTURES, f"{name} must supply a minimal valid document to this suite"
    assert isinstance(_FIXTURES[name][0], cls)


@pytest.mark.parametrize(("name", "cls"), _FORMATS, ids=[n for n, _c in _FORMATS])
def test_every_format_adapter_files_a_ledger_it_actually_verifies(
    name: str, cls: type[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Filing a ledger and then not checking it is the same silence in a nicer shape. Hand the
    # adapter a ledger that says one character went missing: if `verify()` is on the path, the CV
    # becomes a review row; if it is not, the parse returns a confident, incomplete CV (INV-4).
    parser, data, filename = _FIXTURES[name]
    filed: list[ExtractionAccounting] = []

    def _short(**fields: Any) -> ExtractionAccounting:
        ledger = ExtractionAccounting(**fields)
        filed.append(ledger)
        return replace(ledger, chars_present=ledger.chars_extracted + 1)

    module = importlib.import_module(cls.__module__)
    monkeypatch.setattr(module, "ExtractionAccounting", _short)
    with pytest.raises(ExtractionError, match="only part"):
        parser.parse(data, filename)
    assert filed, f"{name} never built a ledger while parsing a valid document"


@pytest.mark.parametrize(("name", "cls"), _FORMATS, ids=[n for n, _c in _FORMATS])
def test_a_declared_suffix_is_exactly_what_the_adapter_accepts(name: str, cls: type[Any]) -> None:
    # The declaration has to be TRUE, or from_parsers routes a file to a parser that then blames the
    # candidate for it: an extension outside the set is a typed rejection, one inside is not.
    parser, data, _filename = _FIXTURES[name]
    declared = vars(cls)["SUPPORTED_SUFFIXES"]
    with pytest.raises(UnsupportedFormat):
        parser.parse(data, "cv.notaformat")
    for suffix in declared:
        parser.parse(data, f"cv{suffix}")  # must not raise UnsupportedFormat


def test_the_registry_is_built_from_the_adapters_not_beside_them() -> None:
    registry = RegistryDocumentParser.from_parsers(*(fixture[0] for fixture in _FIXTURES.values()))
    expected = {suffix for _n, cls in _FORMATS for suffix in vars(cls)["SUPPORTED_SUFFIXES"]}
    assert expected == registry.SUPPORTED_SUFFIXES


def test_two_parsers_claiming_one_suffix_is_a_startup_crash() -> None:
    # Which parser reads a .txt must never depend on dict insertion order (R-ARCH-5).
    with pytest.raises(ValueError, match="claimed by two parsers"):
        RegistryDocumentParser.from_parsers(TextDocumentParser(), TextDocumentParser())


def test_the_canned_double_cannot_be_routed_a_real_upload() -> None:
    # The test double ships inside the production package, so "nobody would wire it" is a hope, not
    # a property. It owns no format, so a registry BUILT from the adapters cannot route a CV to it
    # -- a canned answer for a real candidate is the most confidently wrong result there is (INV-4).
    # RESIDUAL, pinned here rather than closed: a hand-built map can still name it, and the guard
    # that would forbid `bootstrap` importing a `*.fake` module belongs in scripts/ (not this path).
    double = FakeDocumentParser((Block(BlockId("B1"), "canned"),))
    assert frozenset() == double.SUPPORTED_SUFFIXES
    assert frozenset() == RegistryDocumentParser.from_parsers(double).SUPPORTED_SUFFIXES
    with pytest.raises(UnsupportedFormat):
        RegistryDocumentParser.from_parsers(double).parse(b"x", "cv.txt")


_BALANCED: dict[str, Any] = {
    "source": "fmt",
    "unit": "pages",
    "units_total": 1,
    "units_with_content": 1,
    "units_with_ink": 1,
    "chars_extracted": 5,
    "chars_present": 5,
    "chars_inspected": 5,
}
_LEDGERS: list[tuple[str, dict[str, Any], str | None]] = [
    ("balanced", {}, None),
    ("password-protected", {"protected": True}, "password-protected"),
    ("damaged", {"repaired": True}, "damaged"),
    ("read short", {"chars_present": 9}, "only part"),
    ("read twice", {"chars_extracted": 9}, "read twice"),
    ("a unit with ink but no text", {"units_total": 2, "units_with_ink": 2}, "no text layer"),
    # A document that is ink ALL the way through is not partly read: it keeps its own honest cause
    # (a scan), which the adapter raises -- borrowing the partial-read cause would mislabel it.
    ("every unit unread", {"units_with_content": 0, "units_total": 2, "units_with_ink": 2}, None),
]


@pytest.mark.parametrize(
    ("fields", "message"), [(f, m) for _n, f, m in _LEDGERS], ids=[n for n, _f, _m in _LEDGERS]
)
def test_the_ledger_names_the_cause_the_recruiter_can_act_on(
    fields: dict[str, Any], message: str | None
) -> None:
    # A cause the reader cannot act on is its own defect: "the file is password-protected" gets the
    # candidate to resend it unlocked; "could not read the file" gets the CV thrown away.
    ledger = ExtractionAccounting(**{**_BALANCED, **fields})
    if message is None:
        ledger.verify()
        return
    with pytest.raises(ExtractionError, match=message):
        ledger.verify()


def test_uninspected_text_is_a_flag_not_an_error() -> None:
    # Text the visibility check could not judge DID reach the model, so it is UNKNOWN, not missing:
    # a review flag, never a refusal to score (INV-4/5 flag-not-reject).
    ledger = ExtractionAccounting(**{**_BALANCED, "chars_inspected": 4})
    ledger.verify()
    assert ledger.inspection_incomplete is True
    assert ExtractionAccounting(**_BALANCED).inspection_incomplete is False


def _second_page(build: Any) -> tuple[bytes, Any]:
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 90), "Ahmad Ali - Barista, five years", fontsize=11)
    build(doc.new_page())
    data = doc.tobytes()
    doc.close()
    return data, None


def _raster(page: Any) -> None:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 80))
    pix.set_rect(pix.irect, (235, 235, 235))
    page.insert_image(page.rect, pixmap=pix)


def _vector(page: Any) -> None:
    # Text a designer tool flattened to outlines ("Create Outlines"): visible ink, zero text, zero
    # image resources -- the mechanism the old image-dictionary lookup was structurally blind to.
    for index in range(40):
        top = 100 + index * 8
        page.draw_rect(pymupdf.Rect(72, top, 500, top + 5), color=(0, 0, 0), fill=(0, 0, 0))


def _shading(page: Any) -> None:
    page.draw_circle((300, 400), 120, color=(0.2, 0.3, 0.9), fill=(0.2, 0.3, 0.9))


def _annotation(page: Any) -> None:
    annot = page.add_rect_annot(pymupdf.Rect(72, 100, 400, 300))
    annot.set_colors(stroke=(0, 0, 0), fill=(0, 0, 0))
    annot.update()


def _form_xobject(page: Any) -> None:
    source = pymupdf.open()
    inner = source.new_page()
    inner.draw_rect(pymupdf.Rect(20, 20, 400, 300), color=(0, 0, 0), fill=(0, 0, 0))
    page.show_pdf_page(page.rect, source, 0)  # reaches its ink only through a Form XObject
    source.close()


_MECHANISMS: list[tuple[str, Any, bool]] = [
    ("nothing at all (a Word trailing page)", lambda page: None, False),
    ("a raster image (a scanned certificate)", _raster, True),
    ("vector ink (text flattened to outlines)", _vector, True),
    ("a drawn shape (a logo or infographic)", _shading, True),
    ("an annotation appearance stream", _annotation, True),
    ("ink reached only through a Form XObject", _form_xobject, True),
]


@pytest.mark.parametrize(
    ("build", "inked"), [(b, i) for _n, b, i in _MECHANISMS], ids=[n for n, _b, _i in _MECHANISMS]
)
def test_the_cheap_ink_test_agrees_with_a_full_resolution_render(build: Any, inked: bool) -> None:
    # THE class property, and the reason this is a closure rather than one more special case: the
    # question "is there content on this page we did not read?" is answered by LOOKING at the page,
    # so it is total over every paint mechanism at once. Any mechanism added to the table above --
    # or invented by a PDF generator next year -- is covered by construction, and the high-dpi
    # render is the independent oracle that says so.
    doc = pymupdf.open()
    page = doc.new_page()
    build(page)
    thorough = 0 if page.get_pixmap(dpi=150).is_unicolor else 1
    assert _page_carries_ink(page) == thorough
    assert bool(thorough) is inked
    doc.close()


@pytest.mark.parametrize(
    ("build", "inked"), [(b, i) for _n, b, i in _MECHANISMS], ids=[n for n, _b, _i in _MECHANISMS]
)
def test_a_page_carrying_ink_but_no_text_fails_closed(build: Any, inked: bool) -> None:
    # End to end: a CV whose second page a human can read but the model cannot is UNKNOWN, never a
    # shorter CV -- the must-have proven on that page must not come back "unsupported" (INV-4/5).
    # A page with nothing on it is the precision half: Word emits trailing blanks, and turning
    # those into review rows would make the flag mean nothing.
    data, _ = _second_page(build)
    if not inked:
        assert PdfDocumentParser().parse(data, "cv.pdf").blocks
        return
    with pytest.raises(ExtractionError, match="no text layer"):
        PdfDocumentParser().parse(data, "cv.pdf")
