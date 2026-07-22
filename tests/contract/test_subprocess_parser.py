"""The subprocess sandbox isolates a native hang/crash into a fail-closed review row (ADR-0019)."""

from __future__ import annotations

import os
import time

import pytest

from ghirbal.adapters.outbound.parsing import subprocess_parser as sp
from ghirbal.adapters.outbound.parsing.subprocess_parser import SubprocessDocumentParser
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.domain.cv import ParseResult
from ghirbal.domain.errors import ExtractionError, ResourceLimitExceeded


class _HangingParser:
    """Never returns within the timeout — stands in for a native PyMuPDF/lxml hang."""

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
    assert result.extractor == "text/1"


def test_hanging_parse_is_killed() -> None:
    with pytest.raises(ResourceLimitExceeded):
        SubprocessDocumentParser(_HangingParser(), timeout_seconds=0.5).parse(b"x", "cv.pdf")


def test_crashing_parse_fails_closed() -> None:
    with pytest.raises(ExtractionError):
        SubprocessDocumentParser(_CrashingParser(), timeout_seconds=5.0).parse(b"x", "cv.pdf")


def test_hanging_parse_is_bounded_not_an_open_ended_join() -> None:
    # The old cleanup did an UNBOUNDED proc.join() after terminate(); a native-hung child that
    # ignored the signal would hang the "hard timeout" forever. Prove the whole call returns far
    # under the inner's 30s sleep: timeout plus a small terminate/kill grace, never open-ended.
    parser = SubprocessDocumentParser(_HangingParser(), timeout_seconds=0.3)
    started = time.monotonic()
    with pytest.raises(ResourceLimitExceeded):
        parser.parse(b"x", "cv.pdf")
    assert time.monotonic() - started < 10.0  # nowhere near the inner's 30s


def test_a_failed_start_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    # A spawn/pickle/OS failure at start() must fail CLOSED to a review row (ExtractionError), not
    # crash the request or leak the pipe it already opened (INV-4).
    def _boom(*args: object, **kwargs: object) -> object:
        raise OSError("cannot spawn a parser process")

    monkeypatch.setattr(sp._CTX, "Process", _boom)  # noqa: SLF001 -- exercise the start-failure path
    with pytest.raises(ExtractionError):
        SubprocessDocumentParser(TextDocumentParser(), timeout_seconds=1.0).parse(b"x", "cv.pdf")
