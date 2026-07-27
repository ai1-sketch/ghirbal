"""DOCX parser adapter (python-docx) — a sibling of the text/PDF parsers (ADR-0006).

Extracts every VISIBLE run a human would read, wherever Word put it: body paragraphs, table cells
(tables nested up to 16 levels), every header and footer variant the section switches render,
footnotes, endnotes, comments, content controls, tracked insertions, field results, hyperlinks,
phonetic guides and text boxes. Completeness is the point — text this parser drops is a candidate
judged on a CV they did not submit — so the stories come from the PACKAGE (``docx_ooxml``), not from
python-docx's object model, and the traversal is then CHECKED against what that package holds,
failing closed if the two disagree in either direction (INV-4).

Whether a human can SEE what was read is the third module's job (``docx_paint``): this file decides
what Word would SHOW, that one decides what is readable, and both must cover the SAME run set or a
run is scored uninspected (INV-4). Input is hostile (INV-9): byte, decompression, text, and
10,000-node structural budgets bound the work, and any package error becomes a clean
ExtractionError.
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
from docx.text.run import Run

from ghirbal.adapters.outbound.parsing.docx_ooxml import (
    STRUCTURE,
    TBL,
    UNRENDERED,
    P,
    R,
    T,
    dead_fallbacks,
    hidden_by_wrapper,
    renderable_chars,
    rendered_stories,
)
from ghirbal.adapters.outbound.parsing.docx_paint import run_is_hidden
from ghirbal.application.ports.document import ExtractionAccounting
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


def _paragraph_runs(paragraph: Any, dead: set[Any]) -> Iterator[Any]:
    """Every ``w:r`` element whose text contributes to THIS paragraph — including runs nested in a
    ``<w:hyperlink>``, a content control (``<w:sdt>``), a tracked insertion (``<w:ins>``), a field
    result (``<w:fldSimple>``) or, one level deeper, a ``<w:ruby>`` phonetic guide. python-docx's
    ``paragraph.text`` is ``xpath("w:r | w:hyperlink")``, so every other wrapper's text was DROPPED
    outright (measured, 1.2.0). Extraction and detection must read the SAME run set (INV-4).

    The walk DESCENDS through a yielded run rather than stopping at it: ``w:r`` demonstrably nests
    inside ``w:r`` (ruby puts the base and the guide in inner runs) while ``CT_R.text`` reads DIRECT
    children only, so stopping counted 48 characters as read and emitted none of them. It still
    stops at a nested ``w:p`` — a text box's own paragraphs are visited separately, so nothing is
    read twice — and at a wrapper Word does not render. Iterative: nesting must bound work, never
    the interpreter stack (INV-7)."""
    stack = list(paragraph)[::-1]
    while stack:
        node = stack.pop()
        if node.tag == P or node.tag in UNRENDERED or node in dead:
            continue
        if node.tag == R:
            yield node
        stack.extend(list(node)[::-1])


def _run_chars(element: Any) -> int:
    """What this run EMITS, not what the walk passed over: the direct ``w:t`` children ``CT_R.text``
    consumes. Counting descendant ``w:t`` nodes instead measured the walk against itself, so a ruby
    run whose text python-docx cannot reach was booked as read and arrived as nothing (C03)."""
    return sum(len(node.text or "") for node in element.findall(T))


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
    """Every paragraph of ONE story in document order, however deeply it is wrapped — table cell,
    content control, tracked insertion, text box. ``iter`` is exhaustive, so no wrapper can hide a
    paragraph from it: that is what makes the read complete (INV-4). It is also iterative, so
    nesting bounds work rather than the stack, and each grid position still costs one node visit — a
    merged cell is one XML element, so its text is read ONCE, not once per spanned column
    (python-docx's ``row.cells`` hands back the same cell per span; measured 3x)."""
    for element in root.iter(*STRUCTURE):
        if hidden_by_wrapper(element, dead):
            continue
        if element.tag == TBL:
            budget.enter_table(1 + sum(1 for _ in element.iterancestors(TBL)))
            continue
        budget.visit()
        if element.tag == P:
            yield element


class DocxDocumentParser:
    SUPPORTED_SUFFIXES: frozenset[str] = frozenset({".docx"})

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
        if not filename.lower().endswith(tuple(self.SUPPORTED_SUFFIXES)):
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
        # The Document is opened only to own the styles/theme lookups the paint check resolves
        # against (they are package-scoped, so the MAIN part answers for every story); the text
        # itself comes from the package enumeration, which is what makes a forgotten story
        # impossible rather than merely unlikely.
        document = Document(io.BytesIO(data))
        stories = rendered_stories(data)
        parts: list[str] = []
        hidden = False
        total = 0
        read = 0
        expected = 0
        stories_read = 0
        stories_with_text = 0
        budget = _TraversalBudget(_MAX_TABLE_DEPTH, _MAX_STRUCTURE_NODES)
        for _name, root in stories:
            dead = dead_fallbacks(root)
            present = renderable_chars(root, dead)
            expected += present
            stories_with_text += 1 if present else 0
            before = read
            for paragraph in _story_paragraphs(root, budget, dead):
                elements = list(_paragraph_runs(paragraph, dead))
                runs = [Run(element, document) for element in elements]
                text = "".join(run.text for run in runs)
                if text.strip():
                    parts.append(text)
                hidden = hidden or any(run_is_hidden(run) for run in runs)
                read += sum(_run_chars(element) for element in elements)
                total += len(text)
                if total > self._max_text_chars:
                    raise ResourceLimitExceeded("docx text over the char budget")
            stories_read += 1 if read > before else 0
        ExtractionAccounting(
            source="docx",
            unit="stories",
            units_total=len(stories),
            units_with_content=stories_read,
            # "Ink" for a story is the package saying it holds renderable characters, so these two
            # differ exactly when the walk lost a WHOLE story. DOCX's real yardstick is the
            # CHARACTER count below, which is finer and fires first.
            units_with_ink=stories_with_text,
            chars_extracted=read,
            chars_present=expected,
            # Extraction and the paint check consume ONE run list here, so nothing extracted goes
            # uninspected by construction; the PDF sibling's span walk is a genuinely separate
            # projection of its page and can fall short, which is what the field exists to carry.
            chars_inspected=read,
        ).verify()
        return "\n\n".join(parts), hidden
