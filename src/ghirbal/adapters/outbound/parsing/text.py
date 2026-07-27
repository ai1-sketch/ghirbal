"""A dependency-free parser for plain-text / Markdown CVs (a DocumentParser adapter).

The first real parser behind the port. PDF/DOCX adapters are added as siblings.
Input is treated as hostile (INV-9): a byte budget (R-SEC-2), only known extensions,
a robust-but-fail-closed decode (see ``_decode``), and a fail-closed error when nothing
usable is extracted (INV-4).
"""

from __future__ import annotations

import codecs
import re

from ghirbal.application.ports.document import ExtractionAccounting
from ghirbal.domain.cv import ParseResult, segment_blocks
from ghirbal.domain.errors import ExtractionError, ResourceLimitExceeded, UnsupportedFormat
from ghirbal.domain.limits import MAX_CV_BYTES, MAX_CV_TEXT_CHARS
from ghirbal.domain.untrusted_text import input_injection_suspected

_EXTRACTOR = "text/1"

# BOM -> codec. A BOM-less utf-16/32 is NOT guessed: it is vanishingly rare, and guessing risks
# turning a real CV into garbage -- the very bug this function exists to stop.
_BOMS = (
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF32_LE, "utf-32"),  # before UTF-16-LE: its BOM starts with the UTF-16-LE BOM
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)

# Is a legacy single-byte file cp1256-Arabic or cp1252-Western? A genuine Arabic file contains
# Arabic WORDS — runs of 3+ consecutive Arabic-script code points. A Western file misread as cp1256
# shows only ISOLATED/paired Arabic code points: cp1256 maps ~53 accented Latin bytes (the uppercase
# 0xC0-0xDF, á ä å ñ ß …) into the Arabic block, but real orthographies top out at a 2-run.
# So the presence of a 3+ run IS the discriminator. A fractional ratio is NOT: measured, it wrongly
# rejects a genuine Arabic name inside an accented-Latin (e.g. Maghreb French) CV — the accents
# dilute the Arabic below any threshold and mangle it, the mirror of the bug this file exists to
# fix; and it does not help the Western case (an accented CV scores ratio 1.0 anyway). THRESHOLD 3
# is measured, not tuned: raising it to 4 mangles the common Gulf names علي/عمر/نور; lowering it
# reintroduces the European mangle. A review-on-ambiguity variant was measured and rejected too:
# both decodes are valid for every labelled case, while the 2-run that identifies a short Arabic
# token also occurs in the legitimate cp1252 name Þór Sigríðsson; making the difference "material"
# then misses the exact two-byte residual or flags accent-rich Western text. Known residual (pinned
# by tests, inherent to byte-level guesses, NOT threshold-fixable): an isolated <=2-code-point
# Arabic token in an otherwise-Latin CV, and a rare 3-consecutive-uppercase-accent cluster,
# mis-decode — the ASCII body still scores. Validated on a European + Gulf corpus in the red-team
# and re-pinned by a labelled four-class matrix (ADR-0026).
_ARABIC_WORD = re.compile(r"[؀-ۿݐ-ݿ]{3,}")


def _decode(data: bytes, filename: str) -> str:
    """Decode an uploaded text CV, or fail closed. The SERVER is the only decoder (ADR-0026).

    The browser must never decode it: ``FileReader.readAsText`` assumes UTF-8 and SILENTLY
    substitutes U+FFFD, so an Arabic CV saved by Notepad as "ANSI" (cp1256, long a Windows
    default for Arabic) arrived as pure "�" garbage, scored ~0%, and raised no error at all:
    a silent wrong score on exactly our users' CVs (INV-4). Order: BOM, then UTF-8, then the
    legacy Windows code pages our market uses, else ExtractionError -> a review row.

    The legacy 3-run gate deliberately does not review a lone <=2-code-point ambiguity: the same
    byte shape occurs in legitimate accented-Latin names, so that would increase false review for
    no reliable script decision. The ASCII CV body remains intact in this documented residual.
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
    if arabic and _ARABIC_WORD.search(arabic):
        return arabic
    try:
        return data.decode("cp1252")  # Western legacy (accented names)
    except UnicodeDecodeError as exc:
        raise ExtractionError(filename) from exc


class TextDocumentParser:
    SUPPORTED_SUFFIXES: frozenset[str] = frozenset({".txt", ".md"})

    def __init__(
        self, max_bytes: int = MAX_CV_BYTES, *, max_text_chars: int = MAX_CV_TEXT_CHARS
    ) -> None:
        self._max_bytes = max_bytes
        self._max_text_chars = max_text_chars

    def parse(self, data: bytes, filename: str) -> ParseResult:
        if len(data) > self._max_bytes:
            raise ResourceLimitExceeded(
                f"{filename}: {len(data)} bytes exceeds the {self._max_bytes}-byte budget"
            )
        if not filename.lower().endswith(tuple(self.SUPPORTED_SUFFIXES)):
            raise UnsupportedFormat(filename)
        text = _decode(data, filename)
        # A .txt is ONE story with no container that could hold a second one -- the decode IS the
        # whole file -- so this ledger is balanced by construction. It is stated anyway, and pinned
        # by the port's contract suite, because "this format cannot hide a channel" is a claim that
        # has to be MADE somewhere: the two adapters that also thought so each turned out to be
        # wrong, and the one that never filed a ledger is the one nobody re-checked (audit C03).
        ExtractionAccounting(
            source="text",
            unit="files",
            units_total=1,
            units_with_content=1 if text else 0,
            units_with_ink=1 if text else 0,
            chars_extracted=len(text),
            chars_present=len(text),
            chars_inspected=len(text),  # plain text has no PAINT to be blind to
        ).verify()
        # The byte budget does NOT bound the char count (single-byte decodes ~1 char/byte,
        # so a 2 MB .txt is ~2 M chars — 10x the ceiling). Cap it like pdf/docx so a valid-but-huge
        # CV can't explode segmentation (INV-7, R-SEC-2); over budget -> a review row (INV-4).
        if len(text) > self._max_text_chars:
            raise ResourceLimitExceeded(
                f"{filename}: {len(text)} chars exceeds the {self._max_text_chars}-char budget"
            )
        blocks = segment_blocks(text)
        if not blocks:
            raise ExtractionError(f"{filename}: no text extracted")
        return ParseResult(blocks, input_injection_suspected(text), _EXTRACTOR)
