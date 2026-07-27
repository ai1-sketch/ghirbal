"""What the OPC PACKAGE says Word would show — the DOCX parser's independent yardstick (INV-4).

Split from ``docx.py`` so each file does one job: that module walks python-docx's object model and
builds the text; this one answers "what stories does this package actually hold, and how many
characters do they carry?" straight from the zip, WITHOUT asking the library.

That independence is the whole point. The yardstick used to be summed over exactly the roots the
extraction walked (``section.header``/``section.footer``), so a story the walk never yielded — a
"Different First Page" banner, an even-page header, a footnote part python-docx does not model —
was subtracted from BOTH sides and the shortfall was arithmetically invisible: the CV scored as
whole with 83 characters of the candidate's own contact block missing (audit C03). Enumerating from
the package instead makes a forgotten story impossible rather than merely unlikely: the reader is
handed this list, so there is no second list to drift from.

The rule is CONTENT-based, not a list of part names: any ``word/**.xml`` part the main document
REFERENCES and that carries a ``w:t`` inside a ``w:p`` is a story. A part type Word invents tomorrow
is therefore read on the day it appears, not on the day someone notices.

CEILINGS (declared, and pinned by tests — not silently covered): (1) DrawingML text, ``a:t`` in
``word/diagrams/*`` (SmartArt) and ``word/charts/*``, is not ``w:t`` and is neither read nor
counted; (2) ``word/glossary/*`` (Building Blocks) is deliberately excluded — Word does not render
it; (3) a header/footer part the section switches turn OFF is likewise excluded, because reading it
would feed the model text no human opening the document can see; (4) a story part referenced only
INDIRECTLY (from another part's .rels, not the main document's) is not enumerated — every story
part Word writes today is a direct relationship of the main document.
"""
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# ^ python-docx ships no type stubs; its use is confined to the DOCX adapter (R-ARCH-1).

from __future__ import annotations

import io
import posixpath
import zipfile
from typing import Any

from docx.oxml.ns import qn
from docx.oxml.parser import parse_xml

P = qn("w:p")
R = qn("w:r")
T = qn("w:t")
TBL = qn("w:tbl")
STRUCTURE = (P, TBL, qn("w:tr"), qn("w:tc"))
# Tracked DELETIONS and the SOURCE half of a tracked move stay out of the CV: Word shows them
# struck through under Show Markup and not at all under the default Simple Markup. The rule is the
# WRAPPER, never the text tag — keying on ``w:delText`` alone let a hand-edited ``<w:del><w:t>``
# feed a retracted claim to the model, since the tag inside a deletion is the attacker's to choose.
UNRENDERED = frozenset({qn("w:del"), qn("w:moveFrom")})
# Word writes a text box TWICE — a modern <mc:Choice> branch and a legacy VML <mc:Fallback> copy of
# the SAME text (measured: a 51-char box counts 102) — and renders the CHOICE, so that fallback is a
# duplicate to skip. python-docx's nsmap publishes no "mc" prefix, hence the literal namespace.
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
MC_ALTERNATE = f"{_MC}AlternateContent"
MC_CHOICE = f"{_MC}Choice"
MC_FALLBACK = f"{_MC}Fallback"

_HEADER_FOOTER_ROOTS = frozenset({qn("w:hdr"), qn("w:ftr")})
_REFERENCES = frozenset({qn("w:headerReference"), qn("w:footerReference")})
_MAIN = "word/document.xml"
_RELS = "word/_rels/document.xml.rels"
_SETTINGS = "word/settings.xml"
_GLOSSARY = "word/glossary/"  # Building Blocks: authored content Word never renders in the document


def _on(toggle: Any) -> bool:
    """An OOXML on/off toggle: present means ON unless it explicitly says otherwise."""
    if toggle is None:
        return False
    return toggle.get(qn("w:val")) not in ("0", "false", "off")


def dead_fallbacks(root: Any) -> set[Any]:
    """The ``mc:Fallback`` branches Word does NOT render — only those whose ``mc:Choice`` sibling
    supplies the same text. Skipping EVERY fallback instead silently dropped the text of an
    ``mc:AlternateContent`` whose Choice requires a namespace Word cannot satisfy: Word then renders
    the FALLBACK, and because the yardstick below skipped it too, the shortfall could never fire
    (INV-4, red-team). Held as a set of LIVE elements — lxml hands back the same proxy while one is
    referenced, so membership by identity is stable for as long as this set exists."""
    dead: set[Any] = set()
    for alternate in root.iter(MC_ALTERNATE):
        if any(any(node.text for node in choice.iter(T)) for choice in alternate.iter(MC_CHOICE)):
            dead.update(alternate.iter(MC_FALLBACK))
    return dead


def hidden_by_wrapper(element: Any, dead: set[Any]) -> bool:
    """Would Word withhold this element because of something it is WRAPPED in? One ancestor walk,
    shared by the reader and the yardstick — if the two ever disagreed about what "rendered" means,
    the completeness check would fire on a document that parsed perfectly (INV-9: a free denial of
    scoring), or stay silent on one that lost text. Same question, same answer, one place."""
    return any(
        ancestor.tag in UNRENDERED or (ancestor.tag == MC_FALLBACK and ancestor in dead)
        for ancestor in element.iterancestors()
    )


def renderable_chars(root: Any, dead: set[Any]) -> int:
    """Every character Word would show from this story — the yardstick the extraction must match.

    Scoped to what a paragraph walk is DEFINED over: a ``w:t`` with no ``w:p`` ancestor is text Word
    does not render and text no paragraph walk could reach, so counting it turned one stray
    body-level run into "only part of the document could be read" on a document that parsed fine
    (measured). The input is hostile (INV-9), so that is a free denial-of-scoring on any CV — and it
    mislabels the cause to the recruiter."""
    return sum(
        len(node.text or "")
        for node in root.iter(T)
        if next(node.iterancestors(P), None) is not None and not hidden_by_wrapper(node, dead)
    )


def _relationship_targets(archive: zipfile.ZipFile) -> dict[str, str]:
    """Relationship id -> package part name, read from the main document's .rels part."""
    try:
        raw = archive.read(_RELS)
    except KeyError:
        return {}
    targets: dict[str, str] = {}
    for relationship in parse_xml(raw):
        rid, target = relationship.get("Id"), relationship.get("Target")
        if rid is None or target is None or relationship.get("TargetMode") == "External":
            continue
        inside = target[1:] if target.startswith("/") else f"word/{target}"
        targets[rid] = posixpath.normpath(inside)
    return targets


def _rendered_header_footers(
    archive: zipfile.ZipFile, document: Any, targets: dict[str, str]
) -> set[str]:
    """The header/footer parts this document actually SHOWS. Word's two per-section switches
    ("Different First Page", "Different Odd & Even Pages") select which of the six variants render,
    so a part whose switch is off is content no human opening the file can see — feeding it to the
    model would be a hidden-content channel, not completeness."""
    try:
        even = _on(parse_xml(archive.read(_SETTINGS)).find(qn("w:evenAndOddHeaders")))
    except KeyError:
        even = False
    rendered: set[str] = set()
    for section in document.iter(qn("w:sectPr")):
        first = _on(section.find(qn("w:titlePg")))
        for reference in section:
            if reference.tag not in _REFERENCES:
                continue
            kind = reference.get(qn("w:type")) or "default"
            if (kind == "first" and not first) or (kind == "even" and not even):
                continue
            name = targets.get(reference.get(qn("r:id")))
            if name is not None:
                rendered.add(name)
    return rendered


def _is_candidate(name: str) -> bool:
    return name.startswith("word/") and name.endswith(".xml") and not name.startswith(_GLOSSARY)


def rendered_stories(data: bytes) -> tuple[tuple[str, Any], ...]:
    """(part name, parsed root) for every story this package would SHOW, main document first.

    This is the parser's ONE enumeration — reader and yardstick both consume it, so neither can hold
    a part list the other does not, which is the whole point (see the module docstring). Candidates
    come from the main document's RELATIONSHIPS rather than from the zip listing: a part nothing
    references is a part Word does not load, and reading the raw listing instead let a stray
    malformed ``word/junk.xml`` — three keystrokes in any zip editor, invisible to Word — fail every
    parse of an otherwise perfect CV, which is a denial of scoring on hostile input (INV-9).

    A part carrying no renderable character is dropped from the list because it contributes nothing
    to either side (Word's footnote separators are the common case).
    """
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        document = parse_xml(archive.read(_MAIN))
        targets = _relationship_targets(archive)
        headers = _rendered_header_footers(archive, document, targets)
        stories = [(_MAIN, document)]
        for name in sorted({n for n in targets.values() if _is_candidate(n)} - {_MAIN}):
            root = parse_xml(archive.read(name))
            if root.tag in _HEADER_FOOTER_ROOTS and name not in headers:
                continue
            if renderable_chars(root, dead_fallbacks(root)) > 0:
                stories.append((name, root))
    return tuple(stories)
