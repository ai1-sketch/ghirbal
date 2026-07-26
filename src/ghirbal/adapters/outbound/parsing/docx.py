"""DOCX parser adapter (python-docx) — a sibling of the text/PDF parsers (ADR-0006).

Extracts every VISIBLE run a human would read, wherever Word put it: body paragraphs, table cells
(tables nested up to 16 levels), each section's headers and footers, content controls, tracked
insertions, field results, hyperlinks and text boxes. Completeness is the point — text this parser
drops is a candidate judged on a CV they did not submit — so the traversal walks the XML and then
CHECKS it read every character Word would show, failing closed if it did not (INV-4). Input is
hostile (INV-9): byte, decompression, text, and 10,000-node structural budgets bound the work, and
any package error becomes a clean ExtractionError.

Whether a human can SEE what was read is the sibling module's job (``docx_paint``): this file
decides what Word would SHOW, that one decides what is readable, and both must cover the SAME run
set or a run is scored uninspected (INV-4).

CEILING (documented, not silently covered): "every character Word would show" is scoped to the
document body, its headers and its footers. Footnote/endnote parts are separate OPC parts that
python-docx does not model, so their text is neither read nor counted — a footnoted CV loses that
text and the completeness check cannot see it.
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
from docx.oxml.ns import qn
from docx.text.run import Run

from ghirbal.adapters.outbound.parsing.docx_paint import run_is_hidden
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
_EXTRACTOR = f"python-docx/{docx.__version__}"

# The tags the traversal keys on. Extraction walks the XML rather than python-docx's containers
# because those publish only ``./w:p | ./w:tbl`` (docx/oxml/document.py:82-88, 1.2.0) and so drop
# every paragraph inside a content control, a text box or a tracked insertion.
_P = qn("w:p")
_R = qn("w:r")
_T = qn("w:t")  # deleted text is <w:delText>, so tracked DELETIONS stay out of the CV by design
_TBL = qn("w:tbl")
_STRUCTURE = (_P, _TBL, qn("w:tr"), qn("w:tc"))
# Word writes a text box TWICE — a modern <mc:Choice> branch and a legacy VML <mc:Fallback> copy of
# the SAME text (measured: a 51-char box counts 102) — and renders the CHOICE, so that fallback is a
# duplicate to skip. python-docx's nsmap publishes no "mc" prefix, hence the literal namespace.
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_MC_ALTERNATE = f"{_MC}AlternateContent"
_MC_CHOICE = f"{_MC}Choice"
_MC_FALLBACK = f"{_MC}Fallback"


def _carries_text(element: Any) -> bool:
    return any(node.text for node in element.iter(_T))


def _dead_fallbacks(root: Any) -> set[Any]:
    """The ``mc:Fallback`` branches Word does NOT render — only those whose ``mc:Choice`` sibling
    supplies the same text. Skipping EVERY fallback instead silently dropped the text of an
    ``mc:AlternateContent`` whose Choice requires a namespace Word cannot satisfy: Word then renders
    the FALLBACK, and because the yardstick below skipped it too, ``read < expected`` could never
    fire (INV-4, red-team). Held as a set of LIVE elements — lxml hands back the same proxy while
    one is referenced, so membership by identity is stable for as long as this set exists."""
    dead: set[Any] = set()
    for alternate in root.iter(_MC_ALTERNATE):
        if any(_carries_text(choice) for choice in alternate.iterchildren(_MC_CHOICE)):
            dead.update(alternate.iterchildren(_MC_FALLBACK))
    return dead


def _in_fallback(element: Any, dead: set[Any]) -> bool:
    return any(fallback in dead for fallback in element.iterancestors(_MC_FALLBACK))


def _own_descendants(element: Any, tag: str, dead: set[Any]) -> Iterator[Any]:
    """``tag`` descendants belonging to THIS paragraph: the walk stops at a nested ``w:p`` (a text
    box's own paragraphs are visited separately, so nothing is read twice) and at a duplicate
    ``mc:Fallback``. Iterative: nesting must bound work, never the interpreter stack (INV-7)."""
    stack = list(element)[::-1]
    while stack:
        node = stack.pop()
        if node.tag == _P or node in dead:
            continue
        if node.tag == tag:
            yield node  # neither w:r nor w:t nests inside itself
            continue
        stack.extend(list(node)[::-1])


def _paragraph_runs(paragraph: Any, story: Any, dead: set[Any]) -> Iterator[Any]:
    """Every run whose text contributes to this paragraph — including runs nested in a
    ``<w:hyperlink>``, a content control (``<w:sdt>``), a tracked insertion (``<w:ins>``) or a field
    result (``<w:fldSimple>``). python-docx's ``paragraph.text`` is ``xpath("w:r | w:hyperlink")``,
    so every other wrapper's text was DROPPED outright (measured, 1.2.0 — an Office CV template puts
    the name and summary in a content control, and Track Changes puts every edit in ``w:ins``).
    Extraction and detection must read the SAME run set, or a run is scored uninspected (INV-4)."""
    for element in _own_descendants(paragraph, _R, dead):
        yield Run(element, story)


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


def _story_paragraphs(root: Any, budget: _TraversalBudget, dead: set[Any]) -> Iterator[Any]:
    """Every paragraph of ONE story (body, header or footer) in document order, however deeply it
    is wrapped — table cell, content control, tracked insertion, text box. ``iter`` is exhaustive,
    so no wrapper can hide a paragraph from it: that is what makes the read complete (INV-4). It is
    also iterative, so nesting bounds work rather than the stack, and each grid position still costs
    one node visit — a merged cell is one XML element, so its text is read ONCE, not once per
    spanned column (python-docx's ``row.cells`` hands back the same cell per span; measured 3x)."""
    for element in root.iter(*_STRUCTURE):
        if _in_fallback(element, dead):
            continue
        if element.tag == _TBL:
            budget.enter_table(1 + sum(1 for _ in element.iterancestors(_TBL)))
            continue
        budget.visit()
        if element.tag == _P:
            yield element


def _stories(document: Any) -> Iterator[tuple[Any, Any]]:
    """(story, root element) for the body and each section's own header/footer. A header/footer
    LINKED to the previous section inherits its content, so re-reading it would duplicate text."""
    yield document, document.element.body
    for section in document.sections:
        for part in (section.header, section.footer):
            if not part.is_linked_to_previous:
                yield part, part._element  # noqa: SLF001 — the w:hdr/w:ftr root is XML-only


def _readable_chars(root: Any, dead: set[Any]) -> int:
    """Every character Word would show from this story — the yardstick the extraction must match.

    Scoped to what the paragraph walk is DEFINED over: a ``w:t`` with no ``w:p`` ancestor is text
    Word does not render and text no paragraph walk could reach, so counting it turned one stray
    body-level run into "only part of the document could be read" on a document that parsed fine
    (measured). The input is hostile (INV-9), so that is a free denial-of-scoring on any CV — and it
    mislabels the cause to the recruiter. The tripwire keeps its full power: a future library gap
    that hides a ``w:p`` still leaves those ``w:t`` counted here."""
    return sum(
        len(node.text or "")
        for node in root.iter(_T)
        if next(node.iterancestors(_P), None) is not None and not _in_fallback(node, dead)
    )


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
        read = 0
        expected = 0
        budget = _TraversalBudget(_MAX_TABLE_DEPTH, _MAX_STRUCTURE_NODES)
        for story, root in _stories(document):
            dead = _dead_fallbacks(root)
            expected += _readable_chars(root, dead)
            for paragraph in _story_paragraphs(root, budget, dead):
                runs = list(_paragraph_runs(paragraph, story, dead))
                text = "".join(run.text for run in runs)
                if text.strip():
                    parts.append(text)
                hidden = hidden or any(run_is_hidden(run) for run in runs)
                read += sum(len(node.text or "") for node in _own_descendants(paragraph, _T, dead))
                total += len(text)
                if total > self._max_text_chars:
                    raise ResourceLimitExceeded("docx text over the char budget")
        if read < expected:
            # A character Word shows that we did not read is a SILENT PARTIAL CV — the exact shape
            # that scores a real candidate's proven requirement "unsupported". The walk above is
            # exhaustive today, so this fires only if a future python-docx/lxml change opens a new
            # gap: the CV then fails closed to a review row instead of quietly losing text (INV-4).
            raise ExtractionError("docx: only part of the document could be read")
        return "\n\n".join(parts), hidden
