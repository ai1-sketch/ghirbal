"""DOCX parser adapter (python-docx) — a sibling of the text/PDF parsers (ADR-0006).

Extracts every VISIBLE run a human would read: body paragraphs, table cells, and each section's
headers and footers. Input is hostile (INV-9): a byte budget, a decompression bound, and any
package error becomes a clean ExtractionError.

Like the PDF sibling it ALSO detects text a human CANNOT see and FLAGS the CV for human review
(INV-4/5: a flag, never a reject; the hidden text is kept so the reviewer can see it). The measured
real-world attack on CV screeners is hidden CONTENT (fake skills/experience), not hidden prompts, so
text-level sanitization is blind to it — the characters are ordinary, only their PAINTING hides
them. Direct-formatting vectors are caught, scanned across EVERY run that contributes to the text —
body, tables, headers/footers, AND runs nested in a ``<w:hyperlink>`` (which ``paragraph.runs``
omits though ``paragraph.text`` includes them — a one-click evasion otherwise): the "hidden" font
effect (``<w:vanish>``) and its forced-vanish twin (``<w:specVanish>``), plus sub-4pt stuffing.
CEILINGS (documented, not silently covered): (1) white-on-white / same-as-background text COLOUR is
not modelled — python-docx exposes no composited render to sample the way PyMuPDF does (ADR-0026);
(2) vanish/specVanish INHERITED from a character/paragraph STYLE (not direct run formatting) is not
resolved — the checks read direct formatting only, and walking the full style/basedOn chain is a
semantic pass we don't do here; (3) drawing-canvas text-box content is not extracted. All are known
gaps, honestly stated, not pretended away.
"""
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# ^ python-docx ships no type stubs; its use is confined to this adapter (R-ARCH-1).

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from typing import Any

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.ns import qn

from ghirbal.domain.cv import ParseResult, input_injection_suspected, segment_blocks
from ghirbal.domain.errors import ExtractionError, ResourceLimitExceeded, UnsupportedFormat
from ghirbal.domain.limits import MAX_CV_BYTES, MAX_CV_TEXT_CHARS

# A DOCX is a zip; the byte budget bounds only the COMPRESSED input. Bound the decompression too, so
# a zip-bomb (tiny compressed, huge inflated) can't OOM the process (INV-7, R-SEC-2).
_MAX_UNCOMPRESSED = 50_000_000
_MAX_ENTRIES = 2_000
_MAX_RATIO = 200
# Sub-4pt text is unreadable at any sane zoom — the classic 0pt/1pt keyword stuffing. Real CV body
# text is 8-12pt and fine print stays >=5pt, so 4 leaves a wide margin (mirrors the PDF sibling).
_MIN_VISIBLE_PT = 4.0


def _run_hidden(run: Any) -> bool:
    """Is this run painted so a human cannot read it? An empty run hides nothing.

    Zero-heuristic, direct-formatting vectors: Word's "Hidden" font effect (``<w:vanish>``) AND its
    forced-vanish twin (``<w:specVanish>``, which ``font.hidden`` is blind to — it maps only to
    ``<w:vanish>`` — and which, unlike vanish, cannot even be revealed via "Show Hidden Text"), plus
    an explicitly-set sub-4pt size. ``font.hidden`` / ``font.size`` are ``None`` when unset (inherit
    a normal style) — only a positive setting hides.
    """
    if not run.text.strip():
        return False
    if run.font.hidden is True:  # <w:vanish> — the toggle-able "Hidden" font effect
        return True
    rpr = run._element.rPr  # noqa: SLF001 — python-docx exposes specVanish only at the XML level
    if rpr is not None and rpr.find(qn("w:specVanish")) is not None:
        return True  # <w:specVanish> — forced-vanish twin font.hidden can't see
    size = run.font.size  # None => inherits a normal style size; only an explicit tiny size hides
    return size is not None and size.pt < _MIN_VISIBLE_PT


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


def _container_paragraphs(container: Any) -> Iterator[Any]:
    """Every paragraph in a container (the document body, a header, or a footer): its own
    paragraphs plus one level of table-cell paragraphs — the shapes real CVs actually use."""
    yield from container.paragraphs
    for table in container.tables:
        for row in table.rows:
            for cell in row.cells:
                yield from cell.paragraphs


def _all_paragraphs(document: Any) -> Iterator[Any]:
    """Body + table cells + each section's header and footer. A header/footer LINKED to the previous
    section inherits its content, so extracting it again would duplicate the text — skip those."""
    yield from _container_paragraphs(document)
    for section in document.sections:
        for part in (section.header, section.footer):
            if not part.is_linked_to_previous:
                yield from _container_paragraphs(part)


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
        except (PackageNotFoundError, zipfile.BadZipFile, KeyError, ValueError) as exc:
            raise ExtractionError(f"{filename}: could not read DOCX") from exc
        blocks = segment_blocks(text)
        if not blocks:
            raise ExtractionError(f"{filename}: no text extracted")
        # hidden paint OR a structural/fluent injection marker -> flag for review, mirroring PDF.
        return ParseResult(blocks, hidden or input_injection_suspected(text))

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
        for para in _all_paragraphs(document):
            text = para.text
            if text.strip():
                parts.append(text)
            hidden = hidden or any(_run_hidden(run) for run in _paragraph_runs(para))
            total += len(text)
            if total > self._max_text_chars:
                raise ResourceLimitExceeded("docx text over the char budget")
        return "\n\n".join(parts), hidden
