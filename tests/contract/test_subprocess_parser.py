"""The subprocess sandbox isolates a native hang/crash into a fail-closed review row (ADR-0019)."""

from __future__ import annotations

import multiprocessing as mp
import os
import threading
import time

import pytest

from ghirbal.adapters.outbound.parsing import subprocess_parser as sp
from ghirbal.adapters.outbound.parsing.subprocess_parser import SubprocessDocumentParser
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.domain.cv import Block, ParseResult
from ghirbal.domain.errors import ExtractionError, ResourceLimitExceeded
from ghirbal.domain.value_objects import BlockId


class _HangingParser:
    """Never returns within the timeout — stands in for a native PyMuPDF/lxml hang."""

    def parse(self, data: bytes, filename: str) -> ParseResult:
        time.sleep(30)
        raise AssertionError("unreachable")  # pragma: no cover


class _CrashingParser:
    """Dies without answering — stands in for a native segfault."""

    def parse(self, data: bytes, filename: str) -> ParseResult:
        os._exit(1)


class _DaemonReportingParser:
    """Reports whether the worker is daemonic — the property that bounds interpreter shutdown."""

    def parse(self, data: bytes, filename: str) -> ParseResult:
        flag = mp.current_process().daemon
        return ParseResult((Block(BlockId("B1"), "x"),), False, f"daemon={flag}")


class _UnpicklableParser:
    """A parser holding a native handle — an OCR/vision adapter or a pooled client, i.e. the next
    format on this project's own roadmap (ADR-0006: scanned PDFs read with the model's vision)."""

    def __init__(self) -> None:
        self._session = threading.Lock()

    def parse(self, data: bytes, filename: str) -> ParseResult:
        raise AssertionError("unreachable")  # pragma: no cover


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


def test_the_parser_child_is_daemonic_so_quitting_is_not_blocked() -> None:
    # multiprocessing's atexit reaper JOINS every non-daemon child with NO timeout, so quitting
    # during a batch froze the app for the rest of the parse budget -- measured 5.5s of a 6s parse,
    # AFTER "event=shutdown" was logged, with nothing to explain it. A daemon child is terminated
    # by that same reaper instead; the child carries no state worth draining (red-team).
    result = SubprocessDocumentParser(_DaemonReportingParser(), timeout_seconds=10.0).parse(
        b"x", "cv.pdf"
    )
    assert result.extractor == "daemon=True"


def test_an_unpicklable_inner_parser_is_rejected_at_composition() -> None:
    # The spawn context pickles the wrapped parser on EVERY parse, an undocumented contract the
    # port cannot express. A parser holding a lock/handle/client used to wire cleanly and then fail
    # per CV as "could not read the file" -- a wrong cause the recruiter acts on. Fail LOUD, once.
    with pytest.raises(ValueError, match="not picklable"):
        SubprocessDocumentParser(_UnpicklableParser(), timeout_seconds=1.0)
