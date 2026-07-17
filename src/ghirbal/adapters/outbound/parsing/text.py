"""A dependency-free parser for plain-text / Markdown CVs (a DocumentParser adapter).

The first real parser behind the port. PDF/DOCX adapters are added as siblings.
Input is treated as hostile (INV-9): a byte budget (R-SEC-2), only known extensions,
a robust-but-fail-closed decode (see ``_decode``), and a fail-closed error when nothing
usable is extracted (INV-4).
"""

from __future__ import annotations

import codecs
import re

from ghirbal.domain.cv import ParseResult, input_injection_suspected, segment_blocks
from ghirbal.domain.errors import ExtractionError, ResourceLimitExceeded, UnsupportedFormat
from ghirbal.domain.limits import MAX_CV_BYTES

_SUPPORTED = (".txt", ".md")

# BOM -> codec. A BOM-less utf-16/32 is NOT guessed: it is vanishingly rare, and guessing risks
# turning a real CV into garbage -- the very bug this function exists to stop.
_BOMS = (
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF32_LE, "utf-32"),  # before UTF-16-LE: its BOM starts with the UTF-16-LE BOM
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)

_ARABIC_LETTER = re.compile(r"[؀-ۿݐ-ݿ]")
# A genuinely Arabic cp1256 file is MOSTLY Arabic letters; a Western cp1252 file misread as cp1256
# yields only a few scattered ones (its high bytes map into the Arabic block). 0.3 separates them
# with room to spare, and a wrong guess still falls through to a fail-closed review.
_ARABIC_MIN_RATIO = 0.3


def _arabic_ratio(text: str) -> float:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 0.0
    return sum(1 for c in letters if _ARABIC_LETTER.match(c)) / len(letters)


def _decode(data: bytes, filename: str) -> str:
    """Decode an uploaded text CV, or fail closed. The SERVER is the only decoder (ADR-0026).

    The browser must never decode it: ``FileReader.readAsText`` assumes UTF-8 and SILENTLY
    substitutes U+FFFD, so an Arabic CV saved by Notepad as "ANSI" (cp1256, long a Windows
    default for Arabic) arrived as pure "�" garbage, scored ~0%, and raised no error at all:
    a silent wrong score on exactly our users' CVs (INV-4). Order: BOM, then UTF-8, then the
    legacy Windows code pages our market uses, else ExtractionError -> a review row.
    """
    for bom, codec in _BOMS:
        if data.startswith(bom):
            try:
                return data.decode(codec)
            except UnicodeDecodeError as exc:
                raise ExtractionError(filename) from exc
    if b"\x00" in data:
        # NUL means UTF-16/32 with no BOM, or binary mislabelled .txt. A BOM-less UTF-16 Arabic
        # CV DOES decode as "valid" UTF-8 into mojibake (its high byte is 0x06, not 0x00), so the
        # decode cannot catch it, and guessing endianness risks inventing a CV out of garbage.
        # A real text CV never contains NUL -> fail closed to a review row (INV-4).
        raise ExtractionError(filename)
    try:
        return data.decode("utf-8")  # the modern default; also covers plain ASCII
    except UnicodeDecodeError:
        pass
    # High bytes that are not UTF-8 => a legacy single-byte file. cp1252 maps almost every byte, so
    # a decode error cannot be the test; pick by SCRIPT instead -- if cp1256 yields real Arabic it
    # IS an Arabic ANSI CV, and reading it correctly is what lets that candidate be judged fairly.
    try:
        arabic = data.decode("cp1256")
    except UnicodeDecodeError:
        arabic = ""
    if arabic and _arabic_ratio(arabic) >= _ARABIC_MIN_RATIO:
        return arabic
    try:
        return data.decode("cp1252")  # Western legacy (accented names)
    except UnicodeDecodeError as exc:
        raise ExtractionError(filename) from exc


class TextDocumentParser:
    def __init__(self, max_bytes: int = MAX_CV_BYTES) -> None:
        self._max_bytes = max_bytes

    def parse(self, data: bytes, filename: str) -> ParseResult:
        if len(data) > self._max_bytes:
            raise ResourceLimitExceeded(
                f"{filename}: {len(data)} bytes exceeds the {self._max_bytes}-byte budget"
            )
        if not filename.lower().endswith(_SUPPORTED):
            raise UnsupportedFormat(filename)
        text = _decode(data, filename)
        blocks = segment_blocks(text)
        if not blocks:
            raise ExtractionError(f"{filename}: no text extracted")
        return ParseResult(blocks, input_injection_suspected(text))
