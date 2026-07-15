"""The subprocess sandbox isolates a native hang/crash into a fail-closed review row (ADR-0019)."""

from __future__ import annotations

import os
import time

import pytest

from ghirbal.adapters.outbound.parsing.subprocess_parser import SubprocessDocumentParser
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.domain.cv import ParseResult
from ghirbal.domain.errors import ExtractionError, ResourceLimitExceeded


class _HangingParser:
    """Never returns within the timeout — stands in for a native pypdfium2/lxml hang."""

    def parse(self, data: bytes, filename: str) -> ParseResult:
        time.sleep(30)
        raise AssertionError("unreachable")  # pragma: no cover


class _CrashingParser:
    """Dies without answering — stands in for a native segfault."""

    def parse(self, data: bytes, filename: str) -> ParseResult:
        os._exit(1)


def test_normal_parse_passes_through() -> None:
    result = SubprocessDocumentParser(TextDocumentParser(), timeout_seconds=5.0).parse(
        b"Python developer\n\nLed a team", "cv.txt"
    )
    assert [b.text for b in result.blocks] == ["Python developer", "Led a team"]


def test_hanging_parse_is_killed() -> None:
    with pytest.raises(ResourceLimitExceeded):
        SubprocessDocumentParser(_HangingParser(), timeout_seconds=0.5).parse(b"x", "cv.pdf")


def test_crashing_parse_fails_closed() -> None:
    with pytest.raises(ExtractionError):
        SubprocessDocumentParser(_CrashingParser(), timeout_seconds=5.0).parse(b"x", "cv.pdf")
