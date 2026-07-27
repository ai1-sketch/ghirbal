"""Every CHANNEL a DOCX can carry text through is read, or the CV fails closed (INV-4, audit C03).

The bespoke DOCX suites test the channels somebody thought of. This one enumerates the SPACE:
every element type that can wrap a run, every header/footer slot python-docx publishes (read from
the library, so a seventh variant enumerates itself), every wrapper that WITHHOLDS text crossed with
every text tag that can sit inside it, and a package part with an invented NAME — because the
parser's story rule has to be about CONTENT, not about a list of filenames somebody maintains.

The bug this exists to catch is not "the parse crashed". It is the silent one: a clean parse, a
confident coverage %, and a page of the candidate's own CV that never reached the model. So each
case asserts one of exactly two outcomes — READ, or accounted-for-and-withheld — and never the
third, which is text that vanished with nobody the wiser.
"""

from __future__ import annotations

import io
import zipfile

import pytest
from docx import Document
from docx.document import Document as DocxDocument
from docx.oxml.parser import parse_xml
from docx.section import Section

from ghirbal.adapters.outbound.parsing import docx as docx_adapter
from ghirbal.adapters.outbound.parsing.docx import DocxDocumentParser
from ghirbal.adapters.outbound.parsing.docx_ooxml import UNRENDERED
from ghirbal.application.ports.document import ExtractionAccounting
from ghirbal.domain.errors import GhirbalError

_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
_WPS = 'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"'
_V = 'xmlns:v="urn:schemas-microsoft-com:vml"'
_PAYLOAD = "AWS Solutions Architect Professional 2024"
_VISIBLE = "Ahmed Ali - Software Engineer - Dubai UAE"
_TRACKED = 'w:id="7" w:author="hr" w:date="2024-01-01T00:00:00Z"'


def _save(document: DocxDocument) -> bytes:
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _document(*body_xml: str) -> bytes:
    document = Document()
    document.add_paragraph(_VISIBLE)
    for xml in body_xml:
        document._body._element.append(parse_xml(xml))  # noqa: SLF001 — synthetic Word fixture
    return _save(document)


def _read(data: bytes) -> bool:
    """Did the payload reach the model? A parse that fails CLOSED is not this question's answer —
    it is the other acceptable outcome, so it is raised for the caller to assert on separately."""
    blocks = DocxDocumentParser().parse(data, "cv.docx").blocks
    return any(_PAYLOAD in block.text for block in blocks)


def _run(text: str) -> str:
    return f"<w:r><w:t>{text}</w:t></w:r>"


def _box(inner: str) -> str:
    return f"<w:txbxContent><w:p>{_run(inner)}</w:p></w:txbxContent>"


_SDT = f"<w:sdt {_W}><w:sdtContent><w:p>{_run(_PAYLOAD)}</w:p></w:sdtContent></w:sdt>"
_INS = f"<w:p {_W}><w:ins {_TRACKED}>{_run(_PAYLOAD)}</w:ins></w:p>"
_FIELD = f'<w:p {_W}><w:fldSimple w:instr=" REF cert ">{_run(_PAYLOAD)}</w:fldSimple></w:p>'
_LINK = f'<w:p {_W}><w:hyperlink w:anchor="a">{_run(_PAYLOAD)}</w:hyperlink></w:p>'
_SMART_TAG = f'<w:p {_W}><w:smartTag w:element="place">{_run(_PAYLOAD)}</w:smartTag></w:p>'
_BDO = f'<w:p {_W}><w:bdo w:val="rtl">{_run(_PAYLOAD)}</w:bdo></w:p>'
_MOVE_TO = f"<w:p {_W}><w:moveTo {_TRACKED}>{_run(_PAYLOAD)}</w:moveTo></w:p>"
_CELL = (
    f"<w:tbl {_W}><w:tblPr/><w:tblGrid><w:gridCol w:w='1000'/></w:tblGrid>"
    f"<w:tr><w:tc><w:p>{_run(_PAYLOAD)}</w:p></w:tc></w:tr></w:tbl>"
)
_DRAWING_BOX = (
    f"<w:p {_W} {_WPS}><w:r><w:drawing><wps:wsp><wps:txbx>{_box(_PAYLOAD)}"
    f"</wps:txbx></wps:wsp></w:drawing></w:r></w:p>"
)
_VML_BOX = (
    f"<w:p {_W} {_V}><w:r><w:pict><v:shape><v:textbox>{_box(_PAYLOAD)}"
    f"</v:textbox></v:shape></w:pict></w:r></w:p>"
)
_RUBY = (
    f"<w:p {_W}><w:r><w:ruby><w:rt>{_run(_PAYLOAD)}</w:rt>"
    f"<w:rubyBase>{_run('base')}</w:rubyBase></w:ruby></w:r></w:p>"
)
_DELETION = (
    f"<w:p {_W}><w:del {_TRACKED}><w:r><w:delText>{_PAYLOAD}</w:delText></w:r>"
    f"</w:del>{_run('Kept')}</w:p>"
)
_MOVE_FROM = (
    f"<w:p {_W}><w:moveFrom {_TRACKED}><w:r><w:delText>{_PAYLOAD}</w:delText></w:r>"
    f"</w:moveFrom>{_run('Kept')}</w:p>"
)

# Every wrapper an ordinary Word document (or a hand-edited one) can put between a paragraph and
# its text. "read" is the answer for anything Word SHOWS; "withheld" is the answer for the two
# tracked-change wrappers Word hides, and it is a promise in both directions — the text must not
# reach the model AND the parse must still succeed, i.e. the ledger agreed the text was not there.
_ELEMENT_TYPES: list[tuple[str, str, str]] = [
    ("w:sdt content control", _SDT, "read"),
    ("w:ins tracked insertion", _INS, "read"),
    ("w:fldSimple field result", _FIELD, "read"),
    ("w:hyperlink", _LINK, "read"),
    ("w:smartTag", _SMART_TAG, "read"),
    ("w:bdo bidi override", _BDO, "read"),
    ("w:moveTo tracked move destination", _MOVE_TO, "read"),
    ("w:tbl table cell", _CELL, "read"),
    ("w:txbxContent text box (DrawingML)", _DRAWING_BOX, "read"),
    ("w:txbxContent text box (VML)", _VML_BOX, "read"),
    ("w:ruby phonetic guide (a run inside a run)", _RUBY, "read"),
    ("w:del tracked deletion", _DELETION, "withheld"),
    ("w:moveFrom tracked move source", _MOVE_FROM, "withheld"),
]


@pytest.mark.parametrize(
    ("xml", "expected"),
    [(x, e) for _n, x, e in _ELEMENT_TYPES],
    ids=[n for n, _x, _e in _ELEMENT_TYPES],
)
def test_every_element_type_is_read_or_accounted_as_withheld(xml: str, expected: str) -> None:
    assert _read(_document(xml)) is (expected == "read")


@pytest.mark.parametrize("wrapper", sorted(UNRENDERED))
@pytest.mark.parametrize("text_tag", ["w:t", "w:delText"])
def test_a_withheld_wrapper_hides_text_whatever_tag_it_holds(wrapper: str, text_tag: str) -> None:
    # The class, generated from the parser's OWN wrapper set: the design is "tracked deletions and
    # move sources stay out of the CV", and it must be enforced on the WRAPPER. Enforcing it on the
    # text TAG instead left the choice to the attacker — <w:del><w:t> is three keystrokes in any zip
    # editor, Word still renders it struck through or not at all, and the payload reached the model
    # as an ordinary quotable block. A new wrapper added to UNRENDERED is enumerated here for free.
    local = wrapper.rsplit("}", 1)[-1]
    xml = (
        f"<w:p {_W}><w:{local} {_TRACKED}><w:r><{text_tag}>{_PAYLOAD}</{text_tag}></w:r>"
        f"</w:{local}>{_run('Kept visible line')}</w:p>"
    )
    assert _read(_document(xml)) is False


# python-docx publishes the header/footer slots; reading them from the library rather than typing
# them out is what makes this a CLASS test — a seventh variant in a future release enumerates itself
# and fails here on the day it appears, instead of quietly joining the list of things nobody reads.
_STORY_SLOTS = sorted(
    name
    for name in dir(Section)
    if name in ("header", "footer") or name.endswith(("_page_header", "_page_footer"))
)


def _with_story(slot: str, *, switches: bool = True) -> bytes:
    document = Document()
    document.add_paragraph(_VISIBLE)
    section = document.sections[0]
    section.different_first_page_header_footer = True
    document.settings.odd_and_even_pages_header_footer = True
    part = getattr(section, slot)
    part.is_linked_to_previous = False
    part.paragraphs[0].add_run(_PAYLOAD)
    if not switches:
        section.different_first_page_header_footer = False
        document.settings.odd_and_even_pages_header_footer = False
    return _save(document)


def test_the_story_slots_are_the_six_word_publishes() -> None:
    # Guards the guard: if this drops to two, the parametrisation below silently stops covering the
    # variants that were the reported bug (Word's "Different First Page" / "Odd & Even Pages").
    assert len(_STORY_SLOTS) == 6


@pytest.mark.parametrize("slot", _STORY_SLOTS)
def test_every_header_footer_slot_word_renders_reaches_the_model(slot: str) -> None:
    # THE reported instance: only `section.header`/`section.footer` were walked, so a first-page
    # banner carrying the candidate's contact block and certifications was dropped — and because the
    # yardstick was summed over the same two slots, the shortfall subtracted from BOTH sides and
    # nothing fired. On a one-page CV it was doubly wrong: the parser read the default header, which
    # Word does NOT show when "Different First Page" is on, and dropped the one it does.
    assert _read(_with_story(slot)) is True, slot


@pytest.mark.parametrize("slot", [s for s in _STORY_SLOTS if s.startswith(("first", "even"))])
def test_a_slot_whose_switch_is_off_is_not_read(slot: str) -> None:
    # The mirror, and the reason this is gated rather than "read every part in the zip": with the
    # switch off Word shows nothing from that part, so reading it would feed the model text no human
    # opening the file can see — a hidden-content channel dressed as completeness. It must also NOT
    # fail closed: the ledger has to agree the text is not there (INV-9, a free denial of scoring).
    assert _read(_with_story(slot, switches=False)) is False, slot


_FOOTNOTES = "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"
_RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes"


def _with_part(name: str, body: str = "") -> bytes:
    """Inject a real OPC part — content-type override and document relationship included — so Word
    would load and render it, exactly as a footnoted or commented CV arrives from a candidate."""
    body = body or (
        f'<w:footnotes {_W}><w:footnote w:id="1"><w:p>{_run(_PAYLOAD)}</w:p></w:footnote>'
        f"</w:footnotes>"
    )
    out = io.BytesIO()
    source = _document()
    with zipfile.ZipFile(io.BytesIO(source)) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            raw = src.read(info.filename)
            if info.filename == "[Content_Types].xml":
                override = f'<Override PartName="/{name}" ContentType="{_FOOTNOTES}"/>'
                raw = raw.replace(b"</Types>", f"{override}</Types>".encode())
            if info.filename == "word/_rels/document.xml.rels":
                target = name.removeprefix("word/")  # rels targets are relative to word/
                link = f'<Relationship Id="rIdC1" Type="{_RELS}" Target="{target}"/>'
                raw = raw.replace(b"</Relationships>", f"{link}</Relationships>".encode())
            dst.writestr(info, raw)
        dst.writestr(name, body)
    return out.getvalue()


@pytest.mark.parametrize(
    "name",
    [
        "word/footnotes.xml",
        "word/endnotes.xml",
        "word/comments.xml",
        "word/invented9.xml",  # a part type this parser has never heard of
    ],
)
def test_text_in_any_package_part_reaches_the_model(name: str) -> None:
    # The root closure, stated as a property: the story rule is about CONTENT (a `w:t` inside a
    # `w:p`), not about a list of filenames. Footnotes and comments were the reported instances —
    # separate OPC parts python-docx does not model, so their text was neither read nor counted and
    # a footnoted CV scored confidently without it. The invented name is the CLASS: a part type
    # Word ships next year is read on the day it appears, not on the day someone notices.
    assert _read(_with_part(name)) is True, name


def test_KNOWN_LIMIT_drawingml_text_is_neither_read_nor_counted() -> None:
    # HONEST CEILING, pinned rather than pretended away: the story rule keys on WordprocessingML
    # text (`w:t` inside a `w:p`). SmartArt and chart labels are DrawingML `a:t` in their own parts,
    # so a skills wheel a designer template renders is not read. Counting it instead would fail
    # every such CV closed, which trades a silent gap for a denial of scoring on a common template;
    # reading it needs a DrawingML pass this adapter does not do. Recorded, not overclaimed — the
    # parse must still SUCCEED, i.e. both sides of the ledger agree the text is not there.
    diagram = (
        '<dgm:dataModel xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        f"<dgm:ptLst><dgm:pt><dgm:t><a:p><a:r><a:t>{_PAYLOAD}</a:t></a:r></a:p></dgm:t>"
        "</dgm:pt></dgm:ptLst></dgm:dataModel>"
    )
    assert _read(_with_part("word/diagrams/data1.xml", diagram)) is False


def test_an_unreferenced_junk_part_does_not_deny_scoring() -> None:
    # Enumerating the raw zip listing instead of the RELATIONSHIP graph would make this the cheapest
    # attack on the product: a stray malformed part Word never loads, three keystrokes in any zip
    # editor, and every CV it is dropped into fails to parse (INV-9 — a denial of scoring is an
    # attack on scoring). A part nothing references is a part Word does not read either.
    source = _document(_SDT)
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(source)) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            dst.writestr(info, src.read(info.filename))
        dst.writestr("word/junk.xml", b"<not-well-formed")
    assert _read(out.getvalue()) is True


def test_a_glossary_part_is_not_read() -> None:
    # The declared exclusion, pinned: Building Blocks are authored content Word never renders in the
    # document, so reading them would put a template's boilerplate into the candidate's CV. It must
    # also not fail closed — an excluded part has to be excluded from the yardstick too.
    assert _read(_with_part("word/glossary/document.xml")) is False


def test_a_text_box_is_walked_once_so_the_ledger_balances_exactly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The walk STOPS at a nested `w:p` so a text box's own paragraphs are visited once. Deleting
    # that stop left every DOCX test green while the read counter gained 41 characters of silent
    # headroom per text box -- an over-count is not a harmless surplus, it is exactly how much
    # missing text the completeness check would then fail to notice. So the ledger is pinned as
    # EQUAL, not as "at least": over-reading is its own defect, and it is caught by the same rule.
    filed: list[ExtractionAccounting] = []

    def _record(**fields: object) -> ExtractionAccounting:
        ledger = ExtractionAccounting(**fields)  # pyright: ignore[reportArgumentType]
        filed.append(ledger)
        return ledger

    monkeypatch.setattr(docx_adapter, "ExtractionAccounting", _record)
    data = _document(_DRAWING_BOX)
    blocks = [b.text for b in DocxDocumentParser().parse(data, "cv.docx").blocks]
    assert blocks.count(_PAYLOAD) == 1
    assert filed[-1].chars_extracted == filed[-1].chars_present


def test_nothing_in_this_suite_relies_on_a_crash() -> None:
    # A parse that raises is a legitimate outcome elsewhere, but every case above asserts on BLOCKS,
    # so an ExtractionError would surface as an error rather than a quiet False. Prove the baseline
    # document parses cleanly, or a broken fixture could make "withheld" look satisfied.
    try:
        assert _read(_document()) is False  # no payload in the baseline
    except GhirbalError as exc:  # pragma: no cover - a broken fixture, not a product state
        pytest.fail(f"the baseline fixture does not parse: {exc}")
