"""A shape fill this adapter cannot resolve to ONE colour must abstain, not guess white (ADR-0026).

The recall half — white ink in a text box with no declared fill is flagged — is pinned in
``test_docx_extraction.py``. This file pins the PRECISION half, which nothing did: deleting either
abstain left all 53 DOCX tests green, and with them gone a designer's gradient or photographic
sidebar (white text on a picture fill: the single commonest paid CV template) is reported to the
recruiter as hidden text. A detector that cries wolf on ordinary documents is a detector nobody
reads, which costs exactly the attack the flag exists to catch.

Both branches of the same decision are enumerated from the adapter's OWN fill set, so a fifth
unresolvable DrawingML fill is covered on the day it is added rather than the day it false-flags a
candidate — and the DrawingML and VML halves are tested side by side so they cannot drift apart.
"""

from __future__ import annotations

import io

import pytest
from docx import Document
from docx.document import Document as DocxDocument
from docx.oxml.parser import parse_xml

from ghirbal.adapters.outbound.parsing.docx import DocxDocumentParser
from ghirbal.adapters.outbound.parsing.docx_paint import _DML_UNRESOLVED_FILLS

_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
_WPS = 'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"'
_V = 'xmlns:v="urn:schemas-microsoft-com:vml"'
_ANS = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
_PAYLOAD = "Principal architect, twenty years, led one hundred engineers"
_WHITE_INK = '<w:rPr><w:color w:val="FFFFFF"/></w:rPr>'
_INNER = f"<w:txbxContent><w:p><w:r>{_WHITE_INK}<w:t>{_PAYLOAD}</w:t></w:r></w:p></w:txbxContent>"


def _save(document: DocxDocument) -> bytes:
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _flagged(body_xml: str) -> bool:
    document = Document()
    document.add_paragraph("Ahmed Ali - Software Engineer - Dubai UAE")
    document._body._element.append(parse_xml(body_xml))  # noqa: SLF001 — synthetic Word fixture
    return DocxDocumentParser().parse(_save(document), "cv.docx").injection_suspected


def _drawing_box(shape_xml: str) -> str:
    return (
        f"<w:p {_W} {_WPS} {_ANS}><w:r><w:drawing><wps:wsp>{shape_xml}"
        f"<wps:txbx>{_INNER}</wps:txbx></wps:wsp></w:drawing></w:r></w:p>"
    )


def _vml_box(fill_xml: str) -> str:
    return (
        f"<w:p {_W} {_V}><w:r><w:pict><v:shape>{fill_xml}"
        f"<v:textbox>{_INNER}</v:textbox></v:shape></w:pict></w:r></w:p>"
    )


_UNRESOLVED = sorted(tag.rsplit("}", 1)[-1] for tag in _DML_UNRESOLVED_FILLS)
# The VML twin of the same decision. ``v:fill/@type`` names a fill made of MORE than one colour, so
# every value of it is unresolvable for the same reason the DrawingML tags above are; the adapter
# tests the attribute's presence, and these are the values the VML spec defines for it.
_VML_TYPES = ["gradient", "gradientRadial", "tile", "pattern", "frame"]


def test_the_fill_set_is_the_one_the_adapter_declares() -> None:
    # Guards the guard: an empty or shrunken set would make the parametrisation below vacuous, and
    # a vacuously green precision test is how the abstains went unpinned in the first place.
    assert _UNRESOLVED == ["blipFill", "gradFill", "grpFill", "pattFill"]


@pytest.mark.parametrize("fill", _UNRESOLVED)
def test_an_unresolvable_drawingml_fill_abstains_instead_of_guessing_white(fill: str) -> None:
    # A gradient, a photograph, a pattern or a group fill has no single colour to compare ink
    # against. Falling through to "the shape must be white" turns the standard designer sidebar --
    # white text over a photographic banner -- into a review row on every such CV.
    assert _flagged(_drawing_box(f"<wps:spPr><a:{fill}/></wps:spPr>")) is False


@pytest.mark.parametrize("fill_type", _VML_TYPES)
def test_an_unresolvable_vml_fill_abstains_instead_of_guessing_white(fill_type: str) -> None:
    # The legacy branch, which older Word and several CV generators still emit. Same decision, same
    # answer: `@type` means the shape is painted with more than one colour, so there is nothing to
    # measure contrast against and VML's white DEFAULT must not be assumed in its place.
    assert _flagged(_vml_box(f'<v:fill type="{fill_type}"/>')) is False


def test_a_theme_fill_reference_abstains_instead_of_guessing_white() -> None:
    # The third branch of the same decision: a shape with no direct fill whose STYLE points the fill
    # at a theme slot. Resolving that needs the theme part plus the colour map, a semantic pass this
    # adapter does not do -- so it abstains, exactly as it already does for `w:themeFill`.
    reference = "<wps:style><a:fillRef idx='2'><a:schemeClr val='accent1'/></a:fillRef></wps:style>"
    assert _flagged(_drawing_box(reference)) is False


@pytest.mark.parametrize(
    ("name", "shape_xml", "flagged"),
    [
        ("no fill declared at all -> Word paints white", "", True),
        (
            "a resolvable white solid fill",
            "<wps:spPr><a:solidFill><a:srgbClr val='FFFFFF'/></a:solidFill></wps:spPr>",
            True,
        ),
        (
            "a resolvable dark solid fill",
            "<wps:spPr><a:solidFill><a:srgbClr val='1F3864'/></a:solidFill></wps:spPr>",
            False,
        ),
    ],
)
def test_a_resolvable_fill_is_still_decided_not_abstained(
    name: str, shape_xml: str, *, flagged: bool
) -> None:
    # The control the abstains must not swallow: if abstaining leaked into the resolvable cases the
    # tests above would pass with the detector switched off entirely. White ink on a fill we CAN
    # read is still a decision -- flagged on white, clean on dark (INV-4/5: a flag, never a reject).
    assert _flagged(_drawing_box(shape_xml)) is flagged, name
