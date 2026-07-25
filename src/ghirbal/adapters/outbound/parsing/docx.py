"""DOCX parser adapter (python-docx) — a sibling of the text/PDF parsers (ADR-0006).

Extracts every VISIBLE run a human would read: body paragraphs, table cells (including tables nested
up to 16 levels), and each section's headers and footers. Input is hostile (INV-9): byte,
decompression, text, and 10,000-node structural budgets bound the work, and any package error
becomes a clean ExtractionError.

Like the PDF sibling it ALSO detects text a human CANNOT see and FLAGS the CV for human review
(INV-4/5: a flag, never a reject; the hidden text is kept so the reviewer can see it). The measured
real-world attack on CV screeners is hidden CONTENT (fake skills/experience), not hidden prompts, so
text-level sanitization is blind to it — the characters are ordinary, only their PAINTING hides
them. Direct-formatting vectors are caught, scanned across EVERY run that contributes to the text —
body, tables, headers/footers, AND runs nested in a ``<w:hyperlink>`` (which ``paragraph.runs``
omits though ``paragraph.text`` includes them — a one-click evasion otherwise): the "hidden" font
effect (``<w:vanish>``) and its forced-vanish twin (``<w:specVanish>``), plus sub-4pt stuffing.
Direct explicit RGB near-white text is also caught when its resolved direct run/paragraph/cell
shading (or page background) has the same low contrast; a contrasting dark fill stays clean.
CEILINGS (documented, not silently covered): (1) arbitrary non-white same-colour text, theme/unset/
style-inherited run colour, and highlight/theme/pattern/style-inherited or drawing-composited
backgrounds are not resolved; an encountered ambiguous background fails toward NOT flagging; (2)
vanish/specVanish INHERITED from a character/paragraph STYLE (not direct run formatting) is not
resolved — walking the full style/basedOn chain is a semantic pass we don't do here; (3)
drawing-canvas text-box content is not extracted. All are known gaps, honestly stated, not
pretended away.
"""
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# ^ python-docx ships no type stubs; its use is confined to this adapter (R-ARCH-1).

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from typing import Any

import docx
from docx import Document
from docx.enum.dml import MSO_COLOR_TYPE
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml.ns import qn
from docx.table import Table

from ghirbal.domain.cv import ParseResult, segment_blocks
from ghirbal.domain.errors import (
    ExtractionError,
    GhirbalError,
    ResourceLimitExceeded,
    UnsupportedFormat,
)
from ghirbal.domain.limits import MAX_CV_BYTES, MAX_CV_TEXT_CHARS
from ghirbal.domain.untrusted_text import input_injection_suspected

# A DOCX is a zip; the byte budget bounds only the COMPRESSED input. Bound the decompression too, so
# a zip-bomb (tiny compressed, huge inflated) can't OOM the process (INV-7, R-SEC-2).
_MAX_UNCOMPRESSED = 50_000_000
_MAX_ENTRIES = 2_000
_MAX_RATIO = 200
# Legitimate CV templates occasionally nest layout tables, but not recursively without end. Count
# paragraphs, tables, rows, and cell visits as structural nodes so empty/wide table bombs are
# bounded independently of the extracted-text ceiling (INV-7, R-SEC-2).
_MAX_TABLE_DEPTH = 16
_MAX_STRUCTURE_NODES = 10_000
# Sub-4pt text is unreadable at any sane zoom — the classic 0pt/1pt keyword stuffing. Real CV body
# text is 8-12pt and fine print stays >=5pt, so 4 leaves a wide margin (mirrors the PDF sibling).
_MIN_VISIBLE_PT = 4.0
# Mirror the PDF sibling's measured visibility floor exactly: summed RGB distance in the 0..765
# range. Near-white is a signal only for an explicit RGB run; unset/theme colour is never guessed.
_MIN_CONTRAST = 24
_WHITE = (255, 255, 255)
_HEX_RGB_LENGTH = 6
_MAX_STYLE_DEPTH = 16
_EXTRACTOR = f"python-docx/{docx.__version__}"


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
    document = run.part.package.main_document_part.element
    backgrounds = document.xpath("./w:background")
    if not backgrounds:
        return _WHITE  # ordinary DOCX page/cell/paragraph default
    background = backgrounds[-1]
    if background.get(qn("w:themeColor")) is not None:
        return None
    return _parse_rgb(background.get(qn("w:color")))


def _run_colour_hidden(run: Any) -> bool:
    ink = _explicit_run_rgb(run)
    if ink is None or _distance(ink, _WHITE) >= _MIN_CONTRAST:
        return False
    if _style_background_is_ambiguous(run):
        return False  # a style may paint a contrasting background; precision wins over guessing
    background = _run_background_rgb(run)
    return background is not None and _distance(ink, background) < _MIN_CONTRAST


def _run_hidden(run: Any) -> bool:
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


def _paragraph_runs(paragraph: Any) -> Iterator[Any]:
    """Every run whose text contributes to ``paragraph.text`` — INCLUDING runs nested in a
    ``<w:hyperlink>``. ``paragraph.runs`` omits hyperlink-wrapped runs, but ``paragraph.text``
    INCLUDES their text (verified, python-docx 1.2.0), so a hidden run tucked inside a hyperlink
    would be SCORED yet never flagged — a one-click evasion of this very detector. Walking the inner
    content scans the same run set the extracted text is built from."""
    for item in paragraph.iter_inner_content():
        runs = getattr(item, "runs", None)  # a Hyperlink exposes its inner runs; a Run does not
        if runs is None:
            yield item  # a Run
        else:
            yield from runs  # a Hyperlink -> its inner runs


class _TraversalBudget:
    def __init__(self, max_table_depth: int, max_nodes: int) -> None:
        self._max_table_depth = max_table_depth
        self._max_nodes = max_nodes
        self._visited = 0

    def visit(self) -> None:
        self._visited += 1
        if self._visited > self._max_nodes:
            raise ResourceLimitExceeded(
                f"docx: document structure over the {self._max_nodes}-node budget"
            )

    def enter_table(self, depth: int) -> None:
        if depth > self._max_table_depth:
            raise ResourceLimitExceeded(
                f"docx: table nesting over the {self._max_table_depth}-level budget"
            )
        self.visit()


def _table_paragraphs(table: Any, budget: _TraversalBudget, depth: int) -> Iterator[Any]:
    budget.enter_table(depth)
    for row in table.rows:
        budget.visit()
        for cell in row.cells:
            budget.visit()
            yield from _container_paragraphs(cell, budget, depth)


def _container_paragraphs(
    container: Any, budget: _TraversalBudget, table_depth: int = 0
) -> Iterator[Any]:
    """Every direct paragraph plus every bounded nested table-cell paragraph in a container."""
    for item in container.iter_inner_content():
        if isinstance(item, Table):
            yield from _table_paragraphs(item, budget, table_depth + 1)
            continue
        budget.visit()
        yield item


def _all_paragraphs(document: Any, budget: _TraversalBudget) -> Iterator[Any]:
    """Body + table cells + each section's header and footer. A header/footer LINKED to the previous
    section inherits its content, so extracting it again would duplicate the text — skip those."""
    yield from _container_paragraphs(document, budget)
    for section in document.sections:
        for part in (section.header, section.footer):
            if not part.is_linked_to_previous:
                yield from _container_paragraphs(part, budget)


class DocxDocumentParser:
    def __init__(
        self,
        max_bytes: int = MAX_CV_BYTES,
        *,
        max_uncompressed: int = _MAX_UNCOMPRESSED,
        max_entries: int = _MAX_ENTRIES,
        max_ratio: int = _MAX_RATIO,
        max_text_chars: int = MAX_CV_TEXT_CHARS,
    ) -> None:
        self._max_bytes = max_bytes
        self._max_uncompressed = max_uncompressed
        self._max_entries = max_entries
        self._max_ratio = max_ratio
        self._max_text_chars = max_text_chars

    def parse(self, data: bytes, filename: str) -> ParseResult:
        if len(data) > self._max_bytes:
            raise ResourceLimitExceeded(
                f"{filename}: {len(data)} bytes exceeds the {self._max_bytes}-byte budget"
            )
        if not filename.lower().endswith(".docx"):
            raise UnsupportedFormat(filename)
        try:
            text, hidden = self._extract_text(data)
        except GhirbalError:
            raise  # our own budget/format errors carry the real reason -- never mask them
        except Exception as exc:  # noqa: BLE001 -- INV-9: ANY python-docx/lxml fault -> ExtractionError
            raise ExtractionError(f"{filename}: could not read DOCX") from exc
        blocks = segment_blocks(text)
        if not blocks:
            raise ExtractionError(f"{filename}: no text extracted")
        # hidden paint OR a structural/fluent injection marker -> flag for review, mirroring PDF.
        return ParseResult(blocks, hidden or input_injection_suspected(text), _EXTRACTOR)

    def _guard_zip(self, data: bytes) -> None:
        # Bound decompression BEFORE python-docx inflates it. ZipInfo.file_size is attacker-
        # controlled, so entry-count + ratio are a cheap first gate; the REAL bound is a capped
        # streaming read that aborts once the ACTUAL inflated bytes exceed the budget, so a lying
        # file_size can't slip past. BadZipFile -> parse()'s ExtractionError; a bomb fails closed.
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if len(infos) > self._max_entries:
                raise ResourceLimitExceeded(f"docx: {len(infos)} zip entries over budget")
            for info in infos:
                ratio = info.file_size // info.compress_size if info.compress_size > 0 else 0
                if ratio > self._max_ratio:
                    raise ResourceLimitExceeded("docx: compression ratio over budget")
            inflated = 0
            for info in infos:
                with archive.open(info) as member:
                    while chunk := member.read(65536):
                        inflated += len(chunk)
                        if inflated > self._max_uncompressed:
                            raise ResourceLimitExceeded("docx: decompressed size over budget")

    def _extract_text(self, data: bytes) -> tuple[str, bool]:
        self._guard_zip(data)  # bound decompression before python-docx opens the zip (INV-7)
        document = Document(io.BytesIO(data))
        parts: list[str] = []
        hidden = False
        total = 0
        budget = _TraversalBudget(_MAX_TABLE_DEPTH, _MAX_STRUCTURE_NODES)
        for para in _all_paragraphs(document, budget):
            text = para.text
            if text.strip():
                parts.append(text)
            hidden = hidden or any(_run_hidden(run) for run in _paragraph_runs(para))
            total += len(text)
            if total > self._max_text_chars:
                raise ResourceLimitExceeded("docx text over the char budget")
        return "\n\n".join(parts), hidden
