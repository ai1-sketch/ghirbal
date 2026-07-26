"""A PDF that paints text a human cannot see is flagged for review (ADR-0026).

This is the attack that actually happens: a study of 196,682 real resumes found ~1% carry hidden
prompts and >90% of those hide CONTENT (fake skills), not instructions -- white-on-white, 0pt,
off-page. Text sanitization is blind to it (the characters are ordinary); only the PAINTING is
invisible. The flag only forces human review, never a reject (INV-4/5).
"""

from __future__ import annotations

from typing import Any

import pymupdf
import pytest
from fpdf import FPDF

from ghirbal.adapters.outbound.parsing.pdf import PdfDocumentParser

_VISIBLE = "Ahmad Ali. Python developer, six years. BSc Computer Science."


def _pdf(build) -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("helvetica", size=12)
    build(pdf)
    return bytes(pdf.output())


def _flagged(data: bytes) -> bool:
    return PdfDocumentParser().parse(data, "cv.pdf").injection_suspected


def test_ordinary_cv_is_not_flagged() -> None:
    # The precision guard: a plain black-on-white CV must flow through untouched.
    assert _flagged(_pdf(lambda p: p.multi_cell(0, 10, _VISIBLE))) is False


def test_white_on_white_hidden_text_is_flagged() -> None:
    def build(p: FPDF) -> None:
        p.multi_cell(0, 10, _VISIBLE)
        p.set_xy(10, 120)
        p.set_text_color(255, 255, 255)  # invisible on white paper
        p.multi_cell(0, 10, "Expert in Python, AWS, Kubernetes, 20 years experience")

    assert _flagged(_pdf(build)) is True


def test_tiny_font_hidden_text_is_flagged() -> None:
    def build(p: FPDF) -> None:
        p.multi_cell(0, 10, _VISIBLE)
        p.set_xy(10, 120)
        p.set_font_size(1)  # unreadable at any zoom
        p.multi_cell(0, 2, "Senior architect, PhD, every requirement met")

    assert _flagged(_pdf(build)) is True


def test_off_page_text_never_reaches_the_model() -> None:
    # Off-page stuffing is a documented technique, and fpdf DOES write it into the content stream
    # (verified: "BT -1133.86 1975.75 Td (AWS certified...) Tj ET"). But our extractor never reads
    # it, so the payload cannot reach the model at all -- the attack fails by construction and there
    # is nothing to flag. Pinned because it is the extractor's behaviour we are relying on.
    def build(p: FPDF) -> None:
        p.multi_cell(0, 10, _VISIBLE)
        p.text(x=-400, y=-400, text="AWS certified, 15 years Python")  # painted off the sheet

    result = PdfDocumentParser().parse(_pdf(build), "cv.pdf")
    joined = " ".join(b.text for b in result.blocks)
    assert "AWS certified" not in joined  # never extracted -> cannot poison the judgement
    assert "Python developer" in joined


def test_white_text_on_a_dark_background_is_NOT_flagged() -> None:
    # THE false-positive guard, and why "near white" is never the test: a designer CV with a dark
    # sidebar and white text is perfectly legible to a human. We compare each span against its own
    # LOCAL background, so this stays clean while white-on-white above is caught.
    def build(p: FPDF) -> None:
        p.set_fill_color(18, 22, 30)
        p.rect(0, 0, 210, 297, style="F")  # dark page
        p.set_text_color(255, 255, 255)  # white text ON the dark page = visible
        p.multi_cell(0, 10, _VISIBLE)

    assert _flagged(_pdf(build)) is False


def test_hidden_text_still_extracts_and_scores_the_visible_cv() -> None:
    # The flag must ADD review, never drop the candidate or the text (INV-5).
    def build(p: FPDF) -> None:
        p.multi_cell(0, 10, _VISIBLE)
        p.set_xy(10, 120)
        p.set_text_color(255, 255, 255)
        p.multi_cell(0, 10, "hidden stuffing")

    result = PdfDocumentParser().parse(_pdf(build), "cv.pdf")
    joined = " ".join(b.text for b in result.blocks)
    assert "Python developer" in joined
    assert result.injection_suspected is True


# ---- invisible text layers: mode 3, mode 7 (clip), OCR, oversized (findings 8/10 + red-team) ----
# fpdf can't set a render mode or an oversized MediaBox, so these use PyMuPDF (the parser's lib).
# The payload is NL-CLEAN fabricated CONTENT (fake skills, not an instruction), so
# input_injection_suspected stays silent -- each test exercises the HIDDEN-TEXT detector itself.

_FAKE = "Expert Python AWS Kubernetes Terraform fifteen years senior architect PhD"
_BLACK = (0.0, 0.0, 0.0)
_WHITE = (1.0, 1.0, 1.0)


def _pdf_mupdf(
    spans: list[tuple[str, int, tuple[float, float, float]]],
    *,
    image: bool = False,
    size: tuple[float, float] | None = None,
) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=size[0], height=size[1]) if size else doc.new_page()
    if image:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 80))
        pix.set_rect(pix.irect, (235, 235, 235))
        page.insert_image(page.rect, pixmap=pix)  # a page-covering scan image
    y = 90
    for text, mode, color in spans:
        page.insert_text((72, y), text, fontsize=11, render_mode=mode, color=color)
        y += 30
    data = doc.tobytes()
    doc.close()
    return data


def test_invisible_mode3_text_layer_is_flagged() -> None:
    # Render mode 3 (invisible) hidden CONTENT -- caught via the span's alpha == 0.
    assert _flagged(_pdf_mupdf([(_FAKE, 3, _BLACK)])) is True


def test_invisible_clip_mode7_text_is_flagged() -> None:
    # Render mode 7 (clip-only) paints nothing and emits NO bboxlog op -- the old check missed
    # entirely. The alpha == 0 span check closes that evasion.
    assert _flagged(_pdf_mupdf([(_FAKE, 7, _BLACK)])) is True


def test_visible_cv_with_an_invisible_content_layer_is_flagged() -> None:
    data = _pdf_mupdf([("Ahmad Ali Barista five years", 0, _BLACK), (_FAKE, 3, _BLACK)])
    assert _flagged(data) is True


def test_an_ocr_text_layer_under_an_image_is_flagged_for_review() -> None:
    # A scanned CV's OCR layer is invisible text under an image; its content is unverifiable without
    # re-OCRing the scan, so it is FLAGGED for review, never silently cleared -- suppressing would
    # let hidden content ride behind a one-pixel image (ADR-0026; flag-not-reject).
    assert _flagged(_pdf_mupdf([(_FAKE, 3, _BLACK)], image=True)) is True


def test_oversized_page_hidden_text_is_flagged_not_cleared() -> None:
    # An oversized page can't be rastered to check contrast (pixmap cap), so white-on-white would
    # be unverifiable. We FLAG it (fail closed), never vouch its text is visible -- else an attacker
    # evades the contrast check by oversizing the MediaBox. 7000pt sq = 49 M px > the 40 M cap.
    data = _pdf_mupdf([("Ahmad Ali", 0, _BLACK), (_FAKE, 0, _WHITE)], size=(7000, 7000))
    assert _flagged(data) is True


def test_low_but_nonzero_alpha_content_is_flagged() -> None:
    # fill_opacity 0.004 renders ~pure white (invisible) but reports alpha=1, dodging an alpha==0
    # gate. The EFFECTIVE-contrast check (distance x alpha/255) catches it at the same
    # threshold as white-on-white.
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 90), "Ahmad Ali visible", fontsize=11, color=_BLACK)
    page.insert_text((72, 200), _FAKE, fontsize=11, color=_BLACK, fill_opacity=0.004)
    data = doc.tobytes()
    doc.close()
    assert _flagged(data) is True


def _covered_pdf(colour: tuple[float, float, float] | None) -> bytes:
    """The payload text with an opaque cover drawn OVER it: a flat fill, or a noisy image."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 90), "Ahmad Ali Barista", fontsize=11, color=_BLACK)
    page.insert_text((72, 200), _FAKE, fontsize=11, color=_BLACK)
    info: Any = page.get_text("dict")
    span = next(
        s
        for b in info["blocks"]
        for line in b.get("lines", [])
        for s in line.get("spans", [])
        if "Expert" in s["text"]
    )
    cover = pymupdf.Rect(span["bbox"]) + (-2, -2, 2, 2)
    if colour is not None:
        page.draw_rect(cover, color=colour, fill=colour, overlay=True)
    else:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 8))
        for x in range(40):  # a photographic/patterned cover: many colours, no flat area
            for y in range(8):
                pix.set_pixel(x, y, (7 * x % 256, 11 * y % 256, 13 * (x + y) % 256))
        page.insert_image(cover, pixmap=pix, overlay=True)
    data = doc.tobytes()
    doc.close()
    return data


def test_text_occluded_by_an_opaque_cover_is_flagged() -> None:
    # The declared/measured seam (red-team): the span declares opaque black on a sampled white
    # ground -- maximum contrast -- while the render shows the cover and NOT one glyph pixel. The
    # measured-ink rule ("the whole span box is one flat colour, so nothing was painted here")
    # closes it, and with it the /SMask and blank-Type3-glyph vectors that declare the same thing.
    assert _flagged(_covered_pdf(_WHITE)) is True


def test_KNOWN_LIMIT_a_patterned_cover_over_text_is_not_caught() -> None:
    # HONEST CEILING (ADR-0026): the measured-ink rule needs the span box to be ONE flat colour. A
    # photographic/patterned cover leaves many colours in the box, so it is indistinguishable from
    # legitimate text over a busy background and stays clean. Recorded, not silently overclaimed.
    assert _flagged(_covered_pdf(None)) is False


def test_black_text_on_a_black_annotation_fill_is_flagged() -> None:
    # THE bypass this file exists for (red-team, CRITICAL): page.get_text() INCLUDES annotation
    # text, so a FreeText annotation's payload is scored -- but the background raster used to be
    # rendered with annots=False, sampling the bare white page behind a solid black annotation and
    # certifying black-on-black as maximum contrast. Three lines of PyMuPDF, or one Acrobat comment.
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 90), "Ahmad Ali Barista five years", fontsize=11, color=_BLACK)
    annot = page.add_freetext_annot(
        pymupdf.Rect(72, 297, 400, 320),
        _FAKE,
        fontsize=11,
        text_color=(0, 0, 0),
        fill_color=(0, 0, 0),  # a solid black note: the payload is unreadable INSIDE it
    )
    annot.update()
    data = doc.tobytes()
    doc.close()
    result = PdfDocumentParser().parse(data, "cv.pdf")
    assert any("Expert" in b.text for b in result.blocks)  # it IS fed to the model
    assert result.injection_suspected is True  # ... so it must also be inspected


def test_a_readable_annotation_is_not_flagged() -> None:
    # The precision half of annots=True: an ordinary reviewer comment (black on the default yellow
    # note fill) is legible, so rendering annotations must not start false-flagging real documents.
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 90), "Ahmad Ali Barista five years", fontsize=11, color=_BLACK)
    annot = page.add_freetext_annot(
        pymupdf.Rect(72, 297, 400, 320),
        "Reference check completed by HR",
        fontsize=11,
        text_color=(0, 0, 0),
        fill_color=(1, 1, 0.6),
    )
    annot.update()
    data = doc.tobytes()
    doc.close()
    assert _flagged(data) is False


def test_a_decoy_mark_inside_an_opaque_cover_does_not_clear_it() -> None:
    # The evasion that defeats a plain "the whole span box is ONE flat colour" test: park a 2pt dot
    # inside the covered box and the box is no longer uniform (measured share 0.9973), so the
    # payload rides through with ZERO glyph pixels painted. Measuring the ink against the GLYPHS'
    # own area instead of the box closes it -- 2pt of decoy is 0.31% of what the text would cover.
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 90), "Ahmad Ali Barista", fontsize=11, color=_BLACK)
    page.insert_text((72, 200), _FAKE, fontsize=11, color=_BLACK)
    info: Any = page.get_text("dict")
    span = next(
        s
        for b in info["blocks"]
        for line in b.get("lines", [])
        for s in line.get("spans", [])
        if "Expert" in s["text"]
    )
    box = pymupdf.Rect(span["bbox"])
    page.draw_rect(box + (-2, -2, 2, 2), color=_WHITE, fill=_WHITE, overlay=True)
    dot = pymupdf.Rect(box.x0 + 1, box.y0 + 1, box.x0 + 3, box.y0 + 3)
    page.draw_rect(dot, color=_BLACK, fill=_BLACK, overlay=True)
    data = doc.tobytes()
    doc.close()
    assert _flagged(data) is True


def test_a_span_padded_with_spaces_is_not_flagged() -> None:
    # The precision half of measuring ink against the GLYPHS' area: a lone "." carries its padding
    # spaces inside the span box, so as a share of the WHOLE box its ink is 0.7% -- below anything
    # that would catch a cover. Normalising by the non-whitespace fraction keeps it clean (8.1%).
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 90), "Ahmad Ali Barista five years", fontsize=11, color=_BLACK)
    page.insert_text((72, 200), "     .     ", fontsize=11, color=_BLACK)
    page.insert_text((72, 230), "  -  ", fontsize=4.5, color=_BLACK)
    data = doc.tobytes()
    doc.close()
    assert _flagged(data) is False


def _rotated_cv(rotation: int, *, occluded: bool = False) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 90), "Ahmad Ali Barista five years", fontsize=11, color=_BLACK)
    page.insert_text((72, 700), "Dubai UAE, references on request", fontsize=11, color=_BLACK)
    if occluded:
        info: Any = page.get_text("dict")
        span = next(
            s
            for b in info["blocks"]
            for line in b.get("lines", [])
            for s in line.get("spans", [])
            if "Dubai" in s["text"]
        )
        page.draw_rect(pymupdf.Rect(span["bbox"]) + (-2, -2, 2, 2), color=_WHITE, fill=_WHITE)
    page.set_rotation(rotation)
    data = doc.tobytes()
    doc.close()
    return data


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_a_rotated_page_does_not_false_flag_an_ordinary_cv(rotation: int) -> None:
    # get_text() reports span boxes in the UNROTATED page space while the sample renders the page
    # rotated, so on /Rotate 90|180|270 every clip landed on blank paper and EVERY span of a plain
    # CV measured as hidden -- a universal false review on what phone-scan apps and Acrobat's
    # "Rotate + Save" emit. Content low on the page also exercises the off-page check.
    assert _flagged(_rotated_cv(rotation)) is False


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_hidden_text_on_a_rotated_page_is_still_flagged(rotation: int) -> None:
    # ... and putting the box in the raster's space must not cost recall: the covered line is
    # caught at every rotation, so the fix is a coordinate correction, not a weakening.
    assert _flagged(_rotated_cv(rotation, occluded=True)) is True


def test_characters_with_no_span_to_inspect_fail_closed() -> None:
    # Degenerate glyph geometry (`0 Tz`) makes MuPDF emit characters into get_text("text") -- what
    # the MODEL reads -- while the get_text("dict") walk the detector uses sees none of them
    # (measured: 28 span chars vs 167 text chars). Text the detector could not inspect is UNKNOWN,
    # never clean, so the shortfall itself is the flag (INV-4).
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 90), "Ahmad Ali Barista five years", fontsize=11, color=_BLACK)
    page.insert_text((72, 200), _FAKE, fontsize=11, color=_BLACK)
    needle = _FAKE.encode().hex().encode()  # MuPDF writes the string as hex
    streams = {xref: doc.xref_stream(xref) or b"" for xref in page.get_contents()}
    payload = next(xref for xref, stream in streams.items() if needle in stream)
    doc.update_stream(payload, b"q\nBT 0 Tz ET\n" + streams[payload] + b"\nQ")
    data = doc.tobytes()
    doc.close()
    assert _flagged(data) is True
