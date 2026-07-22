"""The DOCX parser extracts paragraph/table text and fails closed otherwise (ADR-0006)."""

from __future__ import annotations

import io
import zipfile
from typing import Any

import docx
import pytest
from docx import Document
from docx.document import Document as DocxDocument
from docx.enum.dml import MSO_THEME_COLOR
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_COLOR_INDEX
from docx.oxml.parser import parse_xml
from docx.shared import Pt, RGBColor
from docx.text.paragraph import Paragraph

from ghirbal.adapters.outbound.parsing.docx import DocxDocumentParser
from ghirbal.domain.errors import ExtractionError, ResourceLimitExceeded, UnsupportedFormat

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _add_hidden_hyperlink_run(paragraph: Paragraph, text: str) -> None:
    # A <w:vanish> run tucked INSIDE a <w:hyperlink>: paragraph.text includes its text but
    # paragraph.runs excludes it, the exact scored-but-unflagged evasion (python-docx 1.2.0).
    xml = (
        f'<w:hyperlink xmlns:w="{_W_NS}">'
        f"<w:r><w:rPr><w:vanish/></w:rPr><w:t>{text}</w:t></w:r></w:hyperlink>"
    )
    paragraph._p.append(parse_xml(xml))


def _add_spec_vanish_run(paragraph: Paragraph, text: str) -> None:
    # A direct-formatting <w:specVanish/> run — the forced-vanish twin run.font.hidden is blind to
    # (it maps only to <w:vanish>), and which cannot even be revealed via "Show Hidden Text".
    xml = f'<w:r xmlns:w="{_W_NS}"><w:rPr><w:specVanish/></w:rPr><w:t>{text}</w:t></w:r>'
    paragraph._p.append(parse_xml(xml))


def _add_shading(properties: Any, fill: str) -> None:
    xml = f'<w:shd xmlns:w="{_W_NS}" w:val="clear" w:fill="{fill}"/>'
    properties.append(parse_xml(xml))


def _add_theme_shading(properties: Any) -> None:
    xml = f'<w:shd xmlns:w="{_W_NS}" w:themeFill="accent1" w:fill="FFFFFF"/>'
    properties.append(parse_xml(xml))


def _add_page_background(document: DocxDocument, colour: str) -> None:
    xml = f'<w:background xmlns:w="{_W_NS}" w:color="{colour}"/>'
    document._element.insert(0, parse_xml(xml))


def _make_docx(paragraphs: list[str]) -> bytes:
    document = Document()
    for para in paragraphs:
        document.add_paragraph(para)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _save(document: DocxDocument) -> bytes:
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _add_wide_table(document: DocxDocument, row_count: int) -> None:
    rows = "".join(
        f"<w:tr><w:tc><w:p><w:r><w:t>{index:04x}</w:t></w:r></w:p></w:tc></w:tr>"
        for index in range(row_count)
    )
    xml = (
        f'<w:tbl xmlns:w="{_W_NS}"><w:tblPr/><w:tblGrid><w:gridCol w:w="1000"/>'
        f"</w:tblGrid>{rows}</w:tbl>"
    )
    document._body._element.append(parse_xml(xml))  # noqa: SLF001 — hostile synthetic fixture


def test_docx_paragraphs_extracted() -> None:
    data = _make_docx(["Python developer, six years.", "Led a team of five."])
    result = DocxDocumentParser().parse(data, "cv.docx")
    blocks = result.blocks
    joined = " ".join(b.text for b in blocks)
    assert "Python developer" in joined
    assert "Led a team" in joined
    assert result.extractor == f"python-docx/{docx.__version__}"


def test_nested_table_text_is_extracted() -> None:
    document = Document()
    document.add_paragraph("Visible profile summary.")
    outer_cell = document.add_table(rows=1, cols=1).cell(0, 0)
    inner_cell = outer_cell.add_table(rows=1, cols=1).cell(0, 0)
    inner_cell.paragraphs[0].add_run("Nested Python expertise")
    blocks = DocxDocumentParser().parse(_save(document), "cv.docx").blocks
    assert any("Nested Python expertise" in block.text for block in blocks)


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


def test_deeply_nested_tables_fail_closed() -> None:
    document = Document()
    document.add_paragraph("Visible profile summary.")
    cell = document.add_table(rows=1, cols=1).cell(0, 0)
    for _ in range(16):  # the first table plus these sixteen exceeds the 16-level budget
        cell = cell.add_table(rows=1, cols=1).cell(0, 0)
    cell.paragraphs[0].add_run("Unreachable nested claim")
    with pytest.raises(ResourceLimitExceeded, match="16-level budget"):
        DocxDocumentParser().parse(_save(document), "deep.docx")


def test_table_nesting_at_the_depth_limit_is_extracted() -> None:
    document = Document()
    cell = document.add_table(rows=1, cols=1).cell(0, 0)
    for _ in range(15):  # the first table plus these fifteen is exactly the 16-level budget
        cell = cell.add_table(rows=1, cols=1).cell(0, 0)
    cell.paragraphs[0].add_run("Deep but permitted Python expertise")
    blocks = DocxDocumentParser().parse(_save(document), "deep.docx").blocks
    assert any("Deep but permitted Python expertise" in block.text for block in blocks)


def test_wide_table_structure_fails_closed() -> None:
    document = Document()
    document.add_paragraph("Visible profile summary.")
    _add_wide_table(document, row_count=3_400)
    with pytest.raises(ResourceLimitExceeded, match="10000-node budget"):
        DocxDocumentParser().parse(_save(document), "wide.docx")


def test_normal_docx_is_not_flagged() -> None:
    # A no-false-positive guard: ordinary visible text must NOT trip the hidden-paint detector,
    # or every clean CV would land in review and the flag would mean nothing (measure-before-trust).
    result = DocxDocumentParser().parse(_make_docx(["Python developer.", "Led a team."]), "cv.docx")
    assert result.injection_suspected is False


def test_explicit_dark_text_on_default_white_is_not_flagged() -> None:
    document = Document()
    run = document.add_paragraph().add_run("Visible dark body text with normal experience.")
    run.font.color.rgb = RGBColor(24, 32, 42)
    assert DocxDocumentParser().parse(_save(document), "cv.docx").injection_suspected is False


def test_explicit_white_text_on_default_white_is_flagged_for_review() -> None:
    # GHIRBAL-014: unlike an unset/theme colour, direct FFFFFF on the default white page is positive
    # paint evidence. Keep the content for the reviewer; add a flag, never reject it (INV-4/5/7).
    document = Document()
    document.add_paragraph("Visible junior developer profile.")
    hidden = document.add_paragraph().add_run("Principal architect with twenty years experience")
    hidden.font.color.rgb = RGBColor(255, 255, 255)
    result = DocxDocumentParser().parse(_save(document), "cv.docx")
    assert result.injection_suspected is True
    assert any("Principal architect" in block.text for block in result.blocks)


@pytest.mark.parametrize(
    ("rgb", "flagged"),
    [
        pytest.param((248, 248, 248), True, id="distance-21-below-floor"),
        pytest.param((247, 247, 247), False, id="distance-24-at-floor"),
    ],
)
def test_near_white_threshold_mirrors_the_pdf_visibility_floor(
    rgb: tuple[int, int, int], *, flagged: bool
) -> None:
    # Summed distance from white is the PDF sibling's measured floor: <24 flags, ==24 stays clean.
    # The strict boundary protects faint-but-intentional designer text from threshold creep.
    document = Document()
    run = document.add_paragraph().add_run("Portfolio certifications and project experience.")
    run.font.color.rgb = RGBColor(*rgb)
    result = DocxDocumentParser().parse(_save(document), "cv.docx")
    assert result.injection_suspected is flagged


@pytest.mark.parametrize("shading_level", ["run", "paragraph", "cell", "page"])
def test_white_text_on_a_direct_dark_fill_is_not_flagged(shading_level: str) -> None:
    # Load-bearing precision guard: white text is normal in a dark designer sidebar/cell. Resolve
    # the nearest direct w:shd fill instead of treating white itself as hidden (ADR-0026).
    document = Document()
    if shading_level == "cell":
        cell = document.add_table(rows=1, cols=1).cell(0, 0)
        _add_shading(cell._tc.get_or_add_tcPr(), "18222E")
        paragraph = cell.paragraphs[0]
    else:
        paragraph = document.add_paragraph()
    run = paragraph.add_run("Visible white sidebar text with contact details.")
    run.font.color.rgb = RGBColor(255, 255, 255)
    if shading_level == "run":
        _add_shading(run._r.get_or_add_rPr(), "18222E")
    elif shading_level == "paragraph":
        _add_shading(paragraph._p.get_or_add_pPr(), "18222E")
    elif shading_level == "page":
        _add_page_background(document, "18222E")
    assert DocxDocumentParser().parse(_save(document), "cv.docx").injection_suspected is False


def test_theme_shading_abstains_instead_of_false_flagging_its_fallback_fill() -> None:
    # The fallback fill says white, but the default accent1 theme is dark blue. Treating that
    # fallback as the composited background would false-review visible white text.
    document = Document()
    paragraph = document.add_paragraph()
    _add_theme_shading(paragraph._p.get_or_add_pPr())
    run = paragraph.add_run("Visible white text on a theme-coloured heading.")
    run.font.color.rgb = RGBColor(255, 255, 255)
    assert DocxDocumentParser().parse(_save(document), "cv.docx").injection_suspected is False


def test_white_text_on_style_inherited_dark_shading_is_not_flagged() -> None:
    # A designer heading commonly inherits w:shd from its paragraph style, so no shading appears in
    # the run's ancestry. Detect the style paint and abstain instead of assuming the page is white.
    document = Document()
    dark_heading = document.styles.add_style("Dark Heading", WD_STYLE_TYPE.PARAGRAPH)
    style_pPr = dark_heading._element.get_or_add_pPr()  # pyright: ignore
    _add_shading(style_pPr, "18222E")
    paragraph = document.add_paragraph(style="Dark Heading")
    run = paragraph.add_run("Visible white designer heading.")
    run.font.color.rgb = RGBColor(255, 255, 255)
    assert DocxDocumentParser().parse(_save(document), "cv.docx").injection_suspected is False


def test_white_text_on_a_dark_highlight_is_not_flagged() -> None:
    # Highlight is visible background paint but does not use w:shd. Abstain from the colour finding
    # rather than false-review a visibly highlighted designer heading.
    document = Document()
    run = document.add_paragraph().add_run("Visible white highlighted heading.")
    run.font.color.rgb = RGBColor(255, 255, 255)
    run.font.highlight_color = WD_COLOR_INDEX.BLACK
    assert DocxDocumentParser().parse(_save(document), "cv.docx").injection_suspected is False


def test_white_header_text_on_a_dark_page_background_is_not_flagged() -> None:
    # Header XML lives in a separate package part, so its run has no w:document ancestor. Resolve
    # the package's main document background or a legitimate dark-page header would false-review.
    document = Document()
    _add_page_background(document, "18222E")
    body = document.add_paragraph().add_run("Visible white body profile.")
    body.font.color.rgb = RGBColor(255, 255, 255)
    section = document.sections[0]
    section.header.is_linked_to_previous = False
    header = section.header.paragraphs[0].add_run("Visible white contact header.")
    header.font.color.rgb = RGBColor(255, 255, 255)
    assert DocxDocumentParser().parse(_save(document), "cv.docx").injection_suspected is False


def test_theme_run_colour_is_not_used_as_hidden_text_evidence() -> None:
    # A theme colour carries a fallback RGB, but the document theme owns its rendered value. The
    # detector intentionally accepts only direct RGB, preserving the measured precision ceiling.
    document = Document()
    run = document.add_paragraph().add_run("Theme-coloured visible profile heading.")
    run.font.color.theme_color = MSO_THEME_COLOR.LIGHT_1
    assert DocxDocumentParser().parse(_save(document), "cv.docx").injection_suspected is False


def test_hidden_font_run_is_flagged_for_review() -> None:
    # Word's "Hidden" font effect (<w:vanish>) paints text no human reading the CV can see. The
    # measured attack is hidden CONTENT (fake skills), so like the PDF sibling we FLAG for human
    # review (INV-4/5: a flag, never a reject) — and KEEP the text so the reviewer can see it.
    document = Document()
    document.add_paragraph("Visible: junior developer, one year.")
    stuffed = document.add_paragraph().add_run("Senior architect, 15 years, led 50 engineers")
    stuffed.font.hidden = True
    result = DocxDocumentParser().parse(_save(document), "cv.docx")
    assert result.injection_suspected is True  # flagged
    assert any("Senior architect" in b.text for b in result.blocks)  # kept, not silently stripped


def test_hidden_run_inside_nested_table_is_flagged_for_review() -> None:
    document = Document()
    document.add_paragraph("Visible profile summary.")
    outer_cell = document.add_table(rows=1, cols=1).cell(0, 0)
    inner_cell = outer_cell.add_table(rows=1, cols=1).cell(0, 0)
    hidden = inner_cell.paragraphs[0].add_run("Hidden principal engineer claim")
    hidden.font.hidden = True
    result = DocxDocumentParser().parse(_save(document), "cv.docx")
    assert result.injection_suspected is True
    assert any("Hidden principal engineer" in block.text for block in result.blocks)


def test_sub_four_point_run_is_flagged_for_review() -> None:
    # 0pt/1pt/2pt keyword stuffing is invisible at any sane zoom — mirror the PDF _MIN_VISIBLE_PT.
    document = Document()
    document.add_paragraph("Visible normal body text about the candidate.")
    tiny = document.add_paragraph().add_run("kubernetes python rust golang terraform")
    tiny.font.size = Pt(2)
    assert DocxDocumentParser().parse(_save(document), "cv.docx").injection_suspected is True


def test_header_and_footer_text_is_extracted() -> None:
    # Header/footer are VISIBLE to a human but were silently omitted — a requirement whose evidence
    # lives only there would score a confident, wrong "unsupported" with no review (INV-4). Both are
    # now extracted, so the model judges over the full visible document.
    document = Document()
    document.add_paragraph("Body: software engineer.")
    section = document.sections[0]
    section.header.is_linked_to_previous = False
    section.header.paragraphs[0].add_run("Header: PMP certified, ten years.")
    section.footer.is_linked_to_previous = False
    section.footer.paragraphs[0].add_run("Footer: references on request.")
    joined = " ".join(b.text for b in DocxDocumentParser().parse(_save(document), "cv.docx").blocks)
    assert "PMP certified" in joined
    assert "references on request" in joined


def test_spec_vanish_run_is_flagged_for_review() -> None:
    # <w:specVanish> is the forced-vanish twin of <w:vanish>; run.font.hidden is blind to it (maps
    # only to vanish), so a direct-formatting specVanish run was scored yet unflagged — and it hides
    # MORE strongly than the vanish we already flag (can't be toggled visible). (red-team)
    document = Document()
    document.add_paragraph("Visible normal body text.")
    p = document.add_paragraph()
    _add_spec_vanish_run(p, "Distinguished engineer, 25 years, invented Kubernetes")
    result = DocxDocumentParser().parse(_save(document), "cv.docx")
    assert result.injection_suspected is True
    assert any("Distinguished engineer" in b.text for b in result.blocks)


def test_hidden_run_inside_a_hyperlink_is_flagged_for_review() -> None:
    # paragraph.text INCLUDES hyperlink text but paragraph.runs EXCLUDES hyperlink-nested runs, so a
    # <w:vanish> run inside a <w:hyperlink> was SCORED yet never flagged — a one-click bypass
    # (red-team). The scan must cover the same run set the text is built from.
    document = Document()
    p = document.add_paragraph()
    p.add_run("Visible: junior developer.")
    _add_hidden_hyperlink_run(p, "Principal architect, 20 years, led 100 engineers")
    result = DocxDocumentParser().parse(_save(document), "cv.docx")
    assert result.injection_suspected is True  # flagged despite the hyperlink wrapper
    assert any("Principal architect" in b.text for b in result.blocks)  # it WAS scored


def test_hidden_text_in_a_header_is_also_flagged() -> None:
    # The hidden-paint check must cover the newly-extracted header/footer surface too, not only the
    # body — otherwise extending extraction would have opened a fresh blind spot.
    document = Document()
    document.add_paragraph("Body: visible.")
    section = document.sections[0]
    section.header.is_linked_to_previous = False
    sneaky = section.header.paragraphs[0].add_run("Principal engineer, 20 years")
    sneaky.font.hidden = True
    assert DocxDocumentParser().parse(_save(document), "cv.docx").injection_suspected is True


def test_parser_does_not_resolve_xml_entities() -> None:
    # Pin python-docx's entity-safe parser: a DOCX internal entity must NOT expand (XXE /
    # billion-laughs). A dependency bump that re-enables entity resolution fails HERE (INV-1/7).
    element = parse_xml(b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x "EXPANDED">]><r>&x;</r>')
    assert "EXPANDED" not in (element.text or "")
