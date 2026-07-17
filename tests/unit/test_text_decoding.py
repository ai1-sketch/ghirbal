"""Uploaded text CVs are decoded by the SERVER, robustly, or fail closed (ADR-0026).

The bug this pins: the browser used FileReader.readAsText(), which assumes UTF-8 and SILENTLY
substitutes U+FFFD. An Arabic CV saved by Notepad as "ANSI" (cp1256, still a Windows default for
Arabic) arrived as pure "�" garbage, was non-empty, and scored ~0% with NO error -- a silent
wrong score on exactly our users' CVs (INV-4). The client now sends bytes; this is the decoder.
"""

from __future__ import annotations

import pytest

from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.domain.errors import ExtractionError

_AR = "خبرة 6 سنوات في بايثون\nبكالوريوس علوم حاسوب"
_EN = "6 years of Python\nBSc Computer Science"


def _text(data: bytes, name: str = "cv.txt") -> str:
    return "\n".join(b.text for b in TextDocumentParser().parse(data, name).blocks)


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
