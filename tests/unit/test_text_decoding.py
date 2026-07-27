"""Uploaded text CVs are decoded by the SERVER, robustly, or fail closed (ADR-0026).

The bug this pins: the browser used FileReader.readAsText(), which assumes UTF-8 and SILENTLY
substitutes U+FFFD. An Arabic CV saved by Notepad as "ANSI" (cp1256, still a Windows default for
Arabic) arrived as pure "�" garbage, was non-empty, and scored ~0% with NO error -- a silent
wrong score on exactly our users' CVs (INV-4). The client now sends bytes; this is the decoder.
"""

from __future__ import annotations

import pytest

from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.domain.errors import ExtractionError, ResourceLimitExceeded

_AR = "خبرة 6 سنوات في بايثون\nبكالوريوس علوم حاسوب"
_EN = "6 years of Python\nBSc Computer Science"


def _text(data: bytes, name: str = "cv.txt") -> str:
    return "\n".join(b.text for b in TextDocumentParser().parse(data, name).blocks)


def _review_outcome(data: bytes) -> tuple[bool, str]:
    try:
        result = TextDocumentParser().parse(data, "cv.txt")
    except ExtractionError:
        return True, ""  # the application maps an extraction failure to human review (INV-4)
    text = "\n".join(block.text for block in result.blocks)
    return result.injection_suspected, text


def test_utf8_arabic_cv_reads_correctly() -> None:
    assert "بايثون" in _text(_AR.encode("utf-8"))


def test_windows_ansi_arabic_cv_reads_correctly_not_as_garbage() -> None:
    # THE regression: a real Arabic CV from Notepad ("ANSI" = cp1256). It must be read as the actual
    # Arabic -- so the candidate is judged fairly -- never as "�" mojibake, and never rejected.
    out = _text(_AR.encode("cp1256"))
    assert "بايثون" in out and "سنوات" in out
    assert "�" not in out  # no replacement chars survived into what we score


def test_bom_marked_utf16_and_utf8_cvs_read_correctly() -> None:
    for encoding in (
        "utf-16",
        "utf-8-sig",
    ):  # what Notepad's "Unicode"/"UTF-8 with BOM" actually write
        assert "بايثون" in _text(_AR.encode(encoding)), encoding


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_bomless_utf16_fails_closed_rather_than_being_guessed(encoding: str) -> None:
    # A BOM-less UTF-16 Arabic CV decodes as "valid" UTF-8 into mojibake (high byte 0x06), so the
    # decode cannot catch it -- the NUL check does. Rare; a review row beats a garbage score.
    with pytest.raises(ExtractionError):
        _text(_AR.encode(encoding))


def test_western_legacy_cv_reads_correctly() -> None:
    assert "café" in _text("Chef at café Zürich\n10 years".encode("cp1252"))


def test_plain_ascii_still_reads() -> None:
    assert "Python" in _text(_EN.encode("ascii"))


def test_undecodable_bytes_fail_closed_never_mojibake() -> None:
    # Random binary must become a review row (ExtractionError), never a "readable" garbage CV.
    with pytest.raises(ExtractionError):
        _text(bytes(range(0, 8)) * 4)


def test_empty_and_invisible_only_still_fail_closed() -> None:
    invisible_only = (chr(0x200B) + chr(0x200F) + chr(0x061C)).encode()
    for data in (b"", invisible_only):
        with pytest.raises(ExtractionError):
            _text(data)


def test_bilingual_cv_mostly_english_with_a_small_arabic_section_reads_the_arabic() -> None:
    # The core fairness case: a Gulf CV that is MOSTLY English with only an Arabic name/section,
    # saved as cp1256. Its Arabic name is a WORD (a 3+ run), so the run-gate reads it as cp1256
    # instead of mangling it to cp1252 mojibake — while the English body is unaffected.
    cv = (
        "Fatima Hassan\n"
        "Data Analyst with 5 years in Power BI and SQL across retail banking.\n"
        "الاسم: فاطمة حسن — محللة بيانات"
    )
    out = _text(cv.encode("cp1256"))
    assert "فاطمة حسن" in out  # the Arabic is read, not mangled
    assert "�" not in out
    assert "Fatima Hassan" in out  # and the English body survives


def test_accented_latin_body_with_an_arabic_name_still_reads_the_arabic() -> None:
    # The Maghreb case a red-team caught: a French-dominant CV (many accented-Latin letters) with an
    # Arabic name, saved as cp1256. A fractional ratio would let the accents dilute the Arabic below
    # any threshold and mangle the name; the run-gate keys on the Arabic WORD instead, so the name
    # is read correctly. This is why the ratio gate was removed, not kept as a "second gate".
    cv = (
        "Ingénieur logiciel expérimenté en systèmes répartis et modélisation.\n"
        "Diplômé, spécialisé, référencé; créé, géré, déployé, éprouvé, réputé.\n"
        "الاسم: محمد الإدريسي"
    )
    out = _text(cv.encode("cp1256"))
    assert "محمد الإدريسي" in out
    assert "�" not in out


def test_a_lone_two_letter_arabic_token_in_a_latin_cv_is_a_known_residual() -> None:
    # Pinned KNOWN behaviour, not a silent surprise (red-team Finding 2). An isolated <=2-letter
    # Arabic token forms no 3-run, and its 2 bytes are indistinguishable from a Latin accent pair,
    # so it decodes as cp1252 (garbled). This is inherent to byte-level guessing — NOT fixable by
    # the threshold (lowering it reintroduces the worse European-name mangle). The ASCII body, which
    # carries the scoreable content, is unaffected. If this ever changes, revisit the trade-off.
    cv = "John Smith\nSenior Engineer, 10 years Python.\nRef: جو"
    out = _text(cv.encode("cp1256"))
    assert "John Smith" in out  # the scoreable English content is intact
    assert "جو" not in out  # documented loss: the lone 2-letter Arabic token is not preserved


@pytest.mark.parametrize(
    ("data", "expected", "absent"),
    [
        pytest.param(_AR.encode("cp1256"), "بايثون", "ÎÈÑÉ", id="pure-arabic-ansi"),
        pytest.param(
            "Þór Sigríðsson\nSoftware Engineer with ten years experience.".encode("cp1252"),
            "Þór Sigríðsson",
            "قَر",
            id="pure-western-accented-latin",
        ),
        pytest.param(
            "John Smith\nSenior Engineer, ten years Python.\nRef: جو".encode("cp1256"),
            "Ref: Ìæ",
            "جو",
            id="short-arabic-name-in-latin-known-residual",
        ),
        pytest.param(
            (
                "Fatima Hassan\nData Analyst with five years in Power BI.\n"
                "الاسم: فاطمة حسن — محللة بيانات"
            ).encode("cp1256"),
            "فاطمة حسن",
            "ÝÇØãÉ",
            id="mixed-gulf-cv",
        ),
    ],
)
def test_labelled_legacy_decode_matrix_has_no_false_review(
    data: bytes, expected: str, absent: str
) -> None:
    # Measurement set for GHIRBAL-028. All four byte streams decode validly under both code pages;
    # a 2-run ambiguity review would catch the residual but also false-review Þór. Keep threshold 3:
    # Arabic and mixed CVs decode correctly, Western stays Western, and the two-byte residual stays
    # explicit without turning an intact Latin body into review noise.
    assert data.decode("cp1256")
    assert data.decode("cp1252")
    reviewed, text = _review_outcome(data)
    assert reviewed is False
    assert expected in text
    assert absent not in text


@pytest.mark.parametrize(
    "name",
    [
        "JOSÉ RODRÍGUEZ",  # accented capitals — cp1256 maps 0xC0-0xDF into the Arabic block
        "Håkon Ørsted",  # Nordic
        "María García Menéndez",  # Spanish
        "JÖRG MÜLLER",  # German capitals + umlauts
        "Hans Weiß",  # eszett (0xDF -> Arabic ك)
        "Þór Sigríðsson",  # Icelandic
    ],
)
def test_western_names_with_accented_capitals_are_not_mangled_into_arabic(name: str) -> None:
    # The fairness REGRESSION the run-gate closes. A mostly-English CV with a European name, saved
    # as cp1252 "ANSI", must decode as cp1252 — its accented letters are isolated, so no Arabic
    # WORD run forms. A bare non-ASCII ratio scored these 1.0 and mangled the name into Arabic junk.
    cv = f"{name}\nSoftware Engineer with 10 years of experience in backend systems.\n"
    out = _text(cv.encode("cp1252"))
    assert name in out  # the name is intact, not Arabic garbage
    assert not any("؀" <= c <= "ۿ" for c in out)  # no Arabic block chars leaked in


def test_text_over_a_small_char_ceiling_fails_closed() -> None:
    # A dense .txt within the byte budget can decode to far more chars than the ceiling; the cap
    # (like pdf/docx) stops it from exploding segmentation (INV-7) -> a review row (INV-4).
    with pytest.raises(ResourceLimitExceeded):
        TextDocumentParser(max_text_chars=10).parse(b"x" * 50, "cv.txt")


def test_a_big_txt_within_the_byte_budget_still_hits_the_char_cap() -> None:
    # The exact bypass fixed: 300k ASCII chars = 300k bytes, under the 2 MB byte budget, but
    # over the 200k char ceiling pdf/docx enforce. Before the cap it sailed into segmentation.
    data = b"a " * 150_000  # ~300k bytes, ~300k chars
    with pytest.raises(ResourceLimitExceeded):
        TextDocumentParser().parse(data, "cv.txt")
