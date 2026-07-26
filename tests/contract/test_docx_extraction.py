"""Every character Word shows reaches the model — exactly once — or the CV fails closed (INV-4).

python-docx's containers publish only ``./w:p | ./w:tbl`` and a paragraph's text only
``w:r | w:hyperlink``, so a content control, a tracked insertion, a field result or a text box —
all of them ORDINARY Office output, no attacker needed — silently vanished from the CV, and the
candidate was judged "unsupported" on evidence that was in the file they sent (red-team).
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from typing import Any

import pytest
from docx import Document
from docx.document import Document as DocxDocument
from docx.oxml.parser import parse_xml
from docx.shared import RGBColor

from ghirbal.adapters.outbound.parsing import docx as docx_adapter
from ghirbal.adapters.outbound.parsing.docx import DocxDocumentParser
from ghirbal.domain.errors import ExtractionError

_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
_MC = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
_WPS = 'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"'
_V = 'xmlns:v="urn:schemas-microsoft-com:vml"'
_A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
_PAYLOAD = "AWS Solutions Architect Professional 2024"
_DARK_FILL = '<wps:spPr><a:solidFill><a:srgbClr val="1F3864"/></a:solidFill></wps:spPr>'
_NO_FILL = "<wps:spPr><a:noFill/></wps:spPr>"
_SYSTEM_FILL = (
    '<wps:spPr><a:solidFill><a:sysClr val="window" lastClr="FFFFFF"/></a:solidFill></wps:spPr>'
)
_THEME_FILL = '<wps:spPr><a:solidFill><a:schemeClr val="accent1"/></a:solidFill></wps:spPr>'


def _document(*body_xml: str) -> bytes:
    document = Document()
    document.add_paragraph("Ahmed Ali - Software Engineer - Dubai UAE")
    for xml in body_xml:
        document._body._element.append(parse_xml(xml))  # noqa: SLF001 — synthetic Word fixture
    return _save(document)


def _save(document: DocxDocument) -> bytes:
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _blocks(data: bytes) -> list[str]:
    return [block.text for block in DocxDocumentParser().parse(data, "cv.docx").blocks]


def _run(text: str, properties: str = "") -> str:
    return f"<w:r>{properties}<w:t>{text}</w:t></w:r>"


_CONTENT_CONTROL = f"<w:sdt {_W}><w:sdtContent><w:p>{_run(_PAYLOAD)}</w:p></w:sdtContent></w:sdt>"
_TRACKED_INSERT = (
    f'<w:p {_W}><w:ins w:id="7" w:author="hr" w:date="2024-01-01T00:00:00Z">'
    f"{_run(_PAYLOAD)}</w:ins></w:p>"
)
_FIELD_RESULT = f'<w:p {_W}><w:fldSimple w:instr=" REF cert ">{_run(_PAYLOAD)}</w:fldSimple></w:p>'
_TRACKED_DELETE = (
    f'<w:p {_W}><w:del w:id="8" w:author="hr" w:date="2024-01-01T00:00:00Z">'
    f"<w:r><w:delText>Retracted claim</w:delText></w:r></w:del>{_run('Kept line')}</w:p>"
)


def _text_box(text: str, properties: str = "", fill: str = "") -> str:
    # What every designer/Canva-style template produces: the modern DrawingML branch AND the legacy
    # VML fallback Word writes beside it, carrying the SAME text.
    inner = f"<w:txbxContent><w:p>{_run(text, properties)}</w:p></w:txbxContent>"
    return (
        f"<w:p {_W} {_MC} {_WPS} {_V} {_A}><w:r><mc:AlternateContent>"
        f'<mc:Choice Requires="wps"><w:drawing><wps:wsp>{fill}<wps:txbx>{inner}</wps:txbx>'
        f"</wps:wsp></w:drawing></mc:Choice>"
        f"<mc:Fallback><w:pict><v:shape><v:textbox>{inner}</v:textbox></v:shape></w:pict>"
        f"</mc:Fallback></mc:AlternateContent></w:r></w:p>"
    )


def _vml_text_box(text: str, properties: str = "", attributes: str = "") -> str:
    # The legacy branch on its own — what older Word and several CV generators still emit.
    inner = f"<w:txbxContent><w:p>{_run(text, properties)}</w:p></w:txbxContent>"
    return (
        f"<w:p {_W} {_V}><w:r><w:pict><v:shape {attributes}>"
        f"<v:textbox>{inner}</v:textbox></v:shape></w:pict></w:r></w:p>"
    )


@pytest.mark.parametrize(
    ("name", "xml"),
    [
        ("content control (w:sdt)", _CONTENT_CONTROL),
        ("tracked insertion (w:ins)", _TRACKED_INSERT),
        ("field result (w:fldSimple)", _FIELD_RESULT),
        ("text box", _text_box(_PAYLOAD)),
    ],
)
def test_wrapped_text_reaches_the_model(name: str, xml: str) -> None:
    assert any(_PAYLOAD in block for block in _blocks(_document(xml))), name


def test_text_box_content_is_read_once_not_twice() -> None:
    # The mc:Fallback branch is a COPY of the mc:Choice text. Reading both would feed the model the
    # same claim twice, and repetition biases an LLM judge toward "supported" (INV-3 granularity).
    assert [b for b in _blocks(_document(_text_box(_PAYLOAD)))].count(_PAYLOAD) == 1


def test_a_merged_table_cell_is_read_once_not_once_per_spanned_column() -> None:
    # python-docx hands back the SAME cell object for every grid column a merge spans, so an
    # ordinary merged header cell in a Word CV layout table was extracted 3x — three distinct
    # BlockIds with byte-identical text, and one claim repeated to the model (red-team).
    document = Document()
    document.add_paragraph("Ahmed Ali - Engineer")
    table = document.add_table(rows=2, cols=3)
    table.cell(0, 0).merge(table.cell(0, 2)).text = _PAYLOAD
    table.cell(1, 0).text = "Dubai"
    assert _blocks(_save(document)).count(_PAYLOAD) == 1


def test_tracked_deletion_stays_out_of_the_cv() -> None:
    # The mirror guard: reading MORE than Word shows is its own wrong answer. Deleted text is
    # <w:delText>, never <w:t>, so a fuller traversal must not resurrect a retracted claim.
    blocks = _blocks(_document(_TRACKED_DELETE))
    assert "Kept line" in blocks
    assert not any("Retracted" in block for block in blocks)


def test_a_hidden_run_inside_a_content_control_is_flagged() -> None:
    # Extending extraction must not open a blind spot: the paint detector has to cover every newly
    # reachable run, or a <w:vanish> run in a content control would be scored yet never inspected.
    data = _document(
        f"<w:sdt {_W}><w:sdtContent><w:p>"
        f"{_run('Principal architect, 20 years', '<w:rPr><w:vanish/></w:rPr>')}"
        f"</w:p></w:sdtContent></w:sdt>"
    )
    result = DocxDocumentParser().parse(data, "cv.docx")
    assert result.injection_suspected is True
    assert any("Principal architect" in block.text for block in result.blocks)


_WHITE_INK = '<w:rPr><w:color w:val="FFFFFF"/></w:rPr>'


def test_white_text_on_a_dark_filled_text_box_is_not_flagged() -> None:
    # The precision half of reading text boxes: the standard designer sidebar is white ink on a
    # shape that DECLARES a dark fill, and it is perfectly legible. Resolving the shape fill keeps
    # it clean — so the abstain the detector used to make here was never what protected it.
    data = _document(_text_box("Visible white sidebar contact details", _WHITE_INK, _DARK_FILL))
    assert DocxDocumentParser().parse(data, "cv.docx").injection_suspected is False


@pytest.mark.parametrize(
    ("name", "xml"),
    [
        ("drawingml text box, no fill declared", _text_box(_PAYLOAD, _WHITE_INK)),
        ("legacy VML text box, no fill declared", _vml_text_box(_PAYLOAD, _WHITE_INK)),
        ("VML text box, white fill", _vml_text_box(_PAYLOAD, _WHITE_INK, 'fillcolor="#FFFFFF"')),
        ("drawingml a:noFill over the white page", _text_box(_PAYLOAD, _WHITE_INK, _NO_FILL)),
        ("drawingml a:sysClr window", _text_box(_PAYLOAD, _WHITE_INK, _SYSTEM_FILL)),
        ("VML shape with filled=f", _vml_text_box(_PAYLOAD, _WHITE_INK, 'filled="f"')),
    ],
)
def test_white_text_in_an_unfilled_text_box_is_flagged(name: str, xml: str) -> None:
    # ... and the attacker twin, which abstaining let through: a text box with NO declared fill
    # renders WHITE (VML's @fillcolor default, and what Word's own text box paints), so white ink on
    # it is unreadable. Reading text boxes without this turned "Insert > Text Box, set the font
    # white" — no XML editing at all — into a contiguous, quotable evidence block anchored to text
    # no human can see (INV-3/4). Extraction is right; certifying it visible was not.
    result = DocxDocumentParser().parse(_document(xml), "cv.docx")
    assert result.injection_suspected is True, name
    assert any(_PAYLOAD in block.text for block in result.blocks), name  # kept, never dropped


def test_KNOWN_LIMIT_a_theme_filled_text_box_is_not_resolved() -> None:
    # HONEST CEILING: `a:schemeClr` names a THEME slot, and resolving it needs the theme part plus
    # the document's colour map — a semantic pass this adapter does not do, exactly as it already
    # abstains on `w:themeFill`. It fails toward NOT flagging, because a theme-filled sidebar with
    # white text is the far commoner document. Recorded, not silently overclaimed.
    data = _document(_text_box(_PAYLOAD, _WHITE_INK, _THEME_FILL))
    assert DocxDocumentParser().parse(data, "cv.docx").injection_suspected is False


def test_explicit_white_body_text_is_still_flagged() -> None:
    # ... and the abstain above is scoped to text boxes only: ordinary white-on-white still flags.
    document = Document()
    document.add_paragraph("Visible junior developer profile.")
    document.add_paragraph().add_run(_PAYLOAD).font.color.rgb = RGBColor(255, 255, 255)
    assert DocxDocumentParser().parse(_save(document), "cv.docx").injection_suspected is True


def test_a_traversal_gap_fails_closed_instead_of_dropping_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The backstop that outlives this file: the walk is exhaustive TODAY, but a python-docx or lxml
    # change could open a new gap tomorrow. Simulate one — the parse must fail closed to a review
    # row, never return a CV that is quietly missing a page of evidence (INV-4).
    complete = docx_adapter._story_paragraphs  # noqa: SLF001 — simulating a future library gap

    def _drops_a_paragraph(root: Any, budget: Any, dead: Any) -> Iterator[Any]:
        return iter(list(complete(root, budget, dead))[:1])

    monkeypatch.setattr(docx_adapter, "_story_paragraphs", _drops_a_paragraph)
    with pytest.raises(ExtractionError, match="only part"):
        DocxDocumentParser().parse(_document(_FIELD_RESULT), "cv.docx")


def test_fallback_text_word_actually_renders_is_not_dropped() -> None:
    # The dedup heuristic's blind spot: an <mc:Choice> requiring a namespace Word cannot satisfy
    # contributes NOTHING, so Word renders the <mc:Fallback>. Skipping every fallback dropped that
    # text silently — and because the yardstick skipped it too, `read < expected` could never fire.
    inner = f"<w:txbxContent><w:p>{_run(_PAYLOAD)}</w:p></w:txbxContent>"
    unsatisfiable = (
        f"<w:p {_W} {_MC} {_V}><w:r><mc:AlternateContent>"
        f'<mc:Choice Requires="zzz"><w:drawing/></mc:Choice>'
        f"<mc:Fallback><w:pict><v:shape><v:textbox>{inner}</v:textbox></v:shape></w:pict>"
        f"</mc:Fallback></mc:AlternateContent></w:r></w:p>"
    )
    assert any(_PAYLOAD in block for block in _blocks(_document(unsatisfiable)))


def test_a_stray_body_level_run_does_not_deny_scoring() -> None:
    # The yardstick must measure the walk against text the walk is DEFINED over. One <w:r> parked at
    # body level — text Word does not render, and three keystrokes in any zip editor — counted as
    # "expected" but could never be "read", so any CV could be given a free "could not read the
    # file" (INV-9: the input is hostile, and a denial of scoring is the cheapest attack on it).
    blocks = _blocks(_document(f"<w:r {_W}><w:t>x</w:t></w:r>", _FIELD_RESULT))
    assert any(_PAYLOAD in block for block in blocks)
