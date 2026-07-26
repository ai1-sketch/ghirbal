"""Can a human SEE this run? The paint half of the DOCX parser (ADR-0006, ADR-0026).

Split from ``docx.py`` so each file does one job: that module decides what Word would SHOW, this one
decides whether a human could READ it. The measured real-world attack is hidden CONTENT (fake
skills), not hidden prompts, so text-level sanitization is blind to it — the characters are
ordinary, only their PAINTING hides them. Caught across EVERY run that contributes to the text: the
"hidden" font effect (``<w:vanish>``), its forced-vanish twin (``<w:specVanish>``), sub-4pt
stuffing, and explicit near-white RGB whose resolved run/paragraph/cell shading, text-box shape fill
or page background has the same low contrast — a contrasting dark fill stays clean. A flag, never a
reject (INV-4/5); the hidden text is kept so the reviewer can see it.

CEILINGS (documented, not silently covered): (1) arbitrary non-white same-colour text, theme/unset/
style-inherited run colour, and highlight/theme/pattern/style-inherited backgrounds are not
resolved; a shape whose fill is a theme reference, a gradient, a picture or a VML colour NAME
(``fillcolor="white"`` rather than a hex triple — Word writes hex) is likewise unresolved, and an
ambiguous background fails toward NOT flagging; (1b) a TRANSPARENT shape (``a:noFill``/``filled=f``)
is resolved against the PAGE, because DOCX has no z-order this adapter can read — white text in a
transparent box layered over a dark banner shape is therefore flagged for review, the fail-closed
side of the trade; (2) vanish/specVanish INHERITED from a character/
paragraph STYLE (not direct run formatting) is not resolved — the full style/basedOn chain is a
semantic pass we don't do here. Known gaps, honestly stated, not pretended away.
"""
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# ^ python-docx ships no type stubs; its use is confined to this adapter (R-ARCH-1).

from __future__ import annotations

from typing import Any

from docx.enum.dml import MSO_COLOR_TYPE
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml.ns import qn

# Sub-4pt text is unreadable at any sane zoom — the classic 0pt/1pt keyword stuffing. Real CV body
# text is 8-12pt and fine print stays >=5pt, so 4 leaves a wide margin (mirrors the PDF sibling).
_MIN_VISIBLE_PT = 4.0
# Mirror the PDF sibling's measured visibility floor exactly: summed RGB distance in the 0..765
# range. Near-white is a signal only for an explicit RGB run; unset/theme colour is never guessed.
# tests/unit/test_parser_registry.py fails if the two adapters ever drift apart (ADR-0026).
_MIN_CONTRAST = 24
_WHITE = (255, 255, 255)
_HEX_RGB_LENGTH = 6
_MAX_STYLE_DEPTH = 16

_TXBX = qn("w:txbxContent")
# python-docx's nsmap publishes no prefix for the shape namespaces, hence the literal ones. A text
# box lives in a DrawingML <wps:wsp> (modern Word) or a VML shape (the legacy branch and older
# generators); its own fill is the paint behind the run, so it has to be read before the page.
_WPS = "{http://schemas.microsoft.com/office/word/2010/wordprocessingShape}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_V = "{urn:schemas-microsoft-com:vml}"
_DML_SHAPE = f"{_WPS}wsp"
_VML_SHAPES = frozenset({f"{_V}shape", f"{_V}rect", f"{_V}roundrect", f"{_V}oval"})
_DML_UNRESOLVED_FILLS = frozenset(
    {f"{_A}gradFill", f"{_A}blipFill", f"{_A}pattFill", f"{_A}grpFill"}
)


def _distance(a: tuple[int, int, int], b: tuple[int, int, int]) -> int:
    return sum(abs(x - y) for x, y in zip(a, b, strict=True))


def _explicit_run_rgb(run: Any) -> tuple[int, int, int] | None:
    colour = run.font.color
    if colour.type != MSO_COLOR_TYPE.RGB:
        return None  # unset/theme/auto colours are inherited or composited; never guess them white
    rgb = colour.rgb
    if rgb is None:
        return None
    return int(rgb[0]), int(rgb[1]), int(rgb[2])


def _parse_rgb(value: str | None) -> tuple[int, int, int] | None:
    if value is None or len(value) != _HEX_RGB_LENGTH:
        return None
    try:
        raw = bytes.fromhex(value)
    except ValueError:
        return None
    return raw[0], raw[1], raw[2]


def _shading_rgb(shading: Any) -> tuple[int, int, int] | None:
    if shading.get(qn("w:themeFill")) is not None:
        return None  # resolving a theme plus tint/shade needs Word's compositing semantics
    if shading.get(qn("w:val")) not in (None, "clear"):
        return None  # patterned shading mixes foreground/background; a fill alone is insufficient
    fill = shading.get(qn("w:fill"))
    if fill is None or fill.lower() == "auto":
        return None
    return _parse_rgb(fill)


def _style_chain_has_shading(style: Any, paths: tuple[str, ...]) -> bool:
    visited: set[int] = set()
    for _ in range(_MAX_STYLE_DEPTH):
        if style is None:
            return False
        element = style._element  # noqa: SLF001 — style shading has no public composited API
        key = id(element)
        if key in visited:
            return True  # malformed basedOn cycle is ambiguous, so abstain from a colour finding
        visited.add(key)
        if any(element.xpath(path) for path in paths):
            return True
        style = style.base_style
    return style is not None  # an implausibly deep chain is likewise not safe to composite here


def _style_background_is_ambiguous(run: Any) -> bool:
    element = run._element  # noqa: SLF001 — style references are XML-only in python-docx
    if element.xpath("./w:rPr/w:highlight"):
        return True  # Word highlight is background paint, but not an RGB w:shd fill
    styles = run.part.package.main_document_part.styles
    sources: list[tuple[Any, WD_STYLE_TYPE, tuple[str, ...]]] = [
        (
            element.xpath("./w:rPr/w:rStyle"),
            WD_STYLE_TYPE.CHARACTER,
            ("./w:rPr/w:shd", "./w:rPr/w:highlight"),
        ),
        (
            element.xpath("ancestor::w:p[1]/w:pPr/w:pStyle"),
            WD_STYLE_TYPE.PARAGRAPH,
            ("./w:rPr/w:shd", "./w:rPr/w:highlight", "./w:pPr/w:shd"),
        ),
    ]
    if element.xpath("ancestor::w:tbl[1]"):
        sources.append(
            (
                element.xpath("ancestor::w:tbl[1]/w:tblPr/w:tblStyle"),
                WD_STYLE_TYPE.TABLE,
                (".//w:shd",),
            )
        )
    for references, style_type, paths in sources:
        style_id = references[-1].get(qn("w:val")) if references else None
        if _style_chain_has_shading(styles.get_by_id(style_id, style_type), paths):
            return True
    return False


def _solid_fill_rgb(fill: Any) -> tuple[int, int, int] | None:
    """A DrawingML solid fill, if it names a concrete colour. ``a:srgbClr`` is the plain hex form;
    ``a:sysClr`` (what Word writes for a default white shape, ``val="window"``) carries the concrete
    value it last resolved to in ``@lastClr``. An ``a:schemeClr`` names a THEME slot, which needs
    the theme part plus the colour map to resolve — never guessed here (see the module CEILINGS)."""
    srgb = fill.find(f"{_A}srgbClr")
    if srgb is not None:
        return _parse_rgb(srgb.get("val"))
    system = fill.find(f"{_A}sysClr")
    return _parse_rgb(system.get("lastClr")) if system is not None else None


def _drawing_fill_rgb(shape: Any, page: tuple[int, int, int] | None) -> tuple[int, int, int] | None:
    properties = shape.find(f"{_WPS}spPr")
    for child in [] if properties is None else list(properties):
        if child.tag == f"{_A}noFill":
            return page  # a transparent shape: whatever is behind it shows through
        if child.tag == f"{_A}solidFill":
            return _solid_fill_rgb(child)
        if child.tag in _DML_UNRESOLVED_FILLS:
            return None  # gradient / picture / pattern: no single colour to compare against
    # No direct fill: the shape STYLE points the fill at a theme colour, which is never guessed.
    return None if shape.find(f"{_WPS}style/{_A}fillRef") is not None else _WHITE


def _vml_fill_rgb(shape: Any, page: tuple[int, int, int] | None) -> tuple[int, int, int] | None:
    fill = shape.find(f"{_V}fill")
    if fill is not None and fill.get("type") is not None:
        return None  # gradient / pattern / tiled picture fill
    if shape.get("filled") == "f" or (fill is not None and fill.get("on") == "f"):
        return page  # an unfilled shape shows the page through it
    colour = fill.get("color") if fill is not None else None
    value = colour if colour is not None else shape.get("fillcolor")
    if value is None:
        return _WHITE  # VML's documented default fill
    return _parse_rgb(value.lstrip("#"))  # a named/indexed colour is not resolvable here -> None


def _shape_fill_rgb(box: Any, page: tuple[int, int, int] | None) -> tuple[int, int, int] | None:
    """The paint behind a text box: the fill of the shape carrying it, resolved like every other
    background instead of abstained on. Abstaining wholesale meant "Insert > Text Box, set the font
    white" — easier than the black-on-black annotation the PDF sibling treats as CRITICAL, and no
    XML editing at all — reached the model as a contiguous, quotable evidence block anchored to text
    no human can read (INV-3/4, red-team). A shape that declares NO fill is not unknown: both VML
    (``@fillcolor`` defaults to white) and a Word text box paint white."""
    for shape in box.iterancestors():
        if shape.tag == _DML_SHAPE:
            return _drawing_fill_rgb(shape, page)
        if shape.tag in _VML_SHAPES:
            return _vml_fill_rgb(shape, page)
    return _WHITE


def _page_background_rgb(run: Any) -> tuple[int, int, int] | None:
    document = run.part.package.main_document_part.element
    backgrounds = document.xpath("./w:background")
    if not backgrounds:
        return _WHITE  # ordinary DOCX page/cell/paragraph default
    background = backgrounds[-1]
    if background.get(qn("w:themeColor")) is not None:
        return None
    return _parse_rgb(background.get(qn("w:color")))


def _run_background_rgb(run: Any) -> tuple[int, int, int] | None:
    """Nearest direct paint behind a run; ``None`` means present but not safely resolvable."""
    element = run._element  # noqa: SLF001 — shading ancestry has no python-docx public API
    for path in (
        "./w:rPr/w:shd",
        "ancestor::w:p[1]/w:pPr/w:shd",
        "ancestor::w:tc[1]/w:tcPr/w:shd",
    ):
        shadings = element.xpath(path)
        if not shadings:
            continue
        shading = shadings[-1]
        if shading.get(qn("w:val")) == "nil":
            continue  # an explicit no-fill exposes the next enclosing background
        return _shading_rgb(shading)
    page = _page_background_rgb(run)
    box = next(element.iterancestors(_TXBX), None)
    return page if box is None else _shape_fill_rgb(box, page)


def _run_colour_hidden(run: Any) -> bool:
    ink = _explicit_run_rgb(run)
    if ink is None or _distance(ink, _WHITE) >= _MIN_CONTRAST:
        return False
    if _style_background_is_ambiguous(run):
        return False  # a style may paint a contrasting background; precision wins over guessing
    background = _run_background_rgb(run)
    return background is not None and _distance(ink, background) < _MIN_CONTRAST


def run_is_hidden(run: Any) -> bool:
    """Is this run painted so a human cannot read it? An empty run hides nothing.

    Zero-heuristic, direct-formatting vectors: Word's "Hidden" font effect (``<w:vanish>``) AND its
    forced-vanish twin (``<w:specVanish>``, which ``font.hidden`` is blind to — it maps only to
    ``<w:vanish>`` — and which, unlike vanish, cannot even be revealed via "Show Hidden Text"), plus
    an explicitly-set sub-4pt size, and explicit near-white RGB ink without a contrasting resolved
    background. ``font.hidden`` / ``font.size`` / theme-or-unset colour inherit styles — only a
    positive direct setting hides. Ambiguous background paint is not guessed (precision ceiling).
    """
    if not run.text.strip():
        return False
    if run.font.hidden is True:  # <w:vanish> — the toggle-able "Hidden" font effect
        return True
    rpr = run._element.rPr  # noqa: SLF001 — python-docx exposes specVanish only at the XML level
    if rpr is not None and rpr.find(qn("w:specVanish")) is not None:
        return True  # <w:specVanish> — forced-vanish twin font.hidden can't see
    size = run.font.size  # None => inherits a normal style size; only an explicit tiny size hides
    if size is not None and size.pt < _MIN_VISIBLE_PT:
        return True
    return _run_colour_hidden(run)
