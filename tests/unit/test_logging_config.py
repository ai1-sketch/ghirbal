"""The logging sink is PII-safe by construction, local, and bounded (ADR-0020, R-PII-1/R-OBS-1)."""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from ghirbal.bootstrap.logging_config import (
    CorrelationFilter,
    NamespaceFilter,
    SafeFormatter,
    configure_logging,
    job_id_var,
    request_id_var,
)
from ghirbal.bootstrap.settings import Settings

_NETWORK_HANDLERS = {
    "SocketHandler",
    "DatagramHandler",
    "HTTPHandler",
    "SMTPHandler",
    "SysLogHandler",
    "QueueHandler",
}


def _record(msg: str, *, name: str = "ghirbal.test", exc_info: object = None) -> logging.LogRecord:
    return logging.LogRecord(name, logging.INFO, "f.py", 1, msg, (), exc_info)  # type: ignore[arg-type]


@pytest.fixture
def _isolate_root_logging() -> Iterator[None]:
    root = logging.getLogger()
    saved_handlers = root.handlers[:]
    saved_level = root.level
    saved_raise = logging.raiseExceptions
    try:
        yield
    finally:
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)
        logging.raiseExceptions = saved_raise


def test_formatter_strips_exception_message_and_chain() -> None:
    fmt = SafeFormatter("%(message)s")
    try:
        try:
            raise ValueError("INNER_cv_secret")
        except ValueError as inner:
            raise RuntimeError("OUTER_cv_secret") from inner
    except RuntimeError:
        out = fmt.format(_record("boom", exc_info=sys.exc_info()))
    assert "INNER_cv_secret" not in out  # chained message dropped
    assert "OUTER_cv_secret" not in out  # top message dropped
    assert "exc_type=RuntimeError" in out  # only the type + frames survive


def test_formatter_escapes_control_chars() -> None:
    out = SafeFormatter("%(message)s").format(_record("a\nFORGED level=ERROR\r\x1b\tb"))
    assert "\n" not in out and "\r" not in out and "\x1b" not in out  # no injection
    assert "\\n" in out and "\\t" in out  # escaped, not stripped


def test_formatter_caps_line_length() -> None:
    out = SafeFormatter("%(message)s").format(_record("x" * 5000))
    assert out.endswith("...truncated=1")
    assert len(out) <= 2000 + len("...truncated=1")


def test_namespace_filter_allows_only_ours_and_uvicorn() -> None:
    keep = NamespaceFilter()
    assert keep.filter(_record("x", name="ghirbal.application.score"))
    assert keep.filter(_record("x", name="uvicorn.error"))
    assert not keep.filter(_record("x", name="httpx"))  # third-party body dropped
    assert not keep.filter(_record("x", name="asyncio"))


def test_correlation_filter_stamps_and_defaults() -> None:
    stamp = CorrelationFilter()
    blank = _record("x")
    stamp.filter(blank)
    # request_id/job_id are stamped dynamically onto the record, so read them via getattr.
    assert getattr(blank, "request_id") == "-" and getattr(blank, "job_id") == "-"  # noqa: B009
    tok_r, tok_j = request_id_var.set("req123"), job_id_var.set("job456")
    try:
        rec = _record("x")
        stamp.filter(rec)
        assert getattr(rec, "request_id") == "req123"  # noqa: B009
        assert getattr(rec, "job_id") == "job456"  # noqa: B009
    finally:
        request_id_var.reset(tok_r)
        job_id_var.reset(tok_j)


def test_configure_installs_only_local_handlers(
    tmp_path: Path, _isolate_root_logging: None
) -> None:
    configure_logging(Settings(data_dir=tmp_path))
    handlers = logging.getLogger().handlers
    kinds = {type(h).__name__ for h in handlers}
    assert "RotatingFileHandler" in kinds
    assert "StreamHandler" in kinds
    assert not (_NETWORK_HANDLERS & kinds)  # INV-1: no network handler class, ever
    streams = [h for h in handlers if type(h).__name__ == "StreamHandler"]
    assert all(getattr(h, "stream", None) is sys.stderr for h in streams)  # stderr, not a socket


def test_every_handler_shares_the_safe_formatter(
    tmp_path: Path, _isolate_root_logging: None
) -> None:
    # exc_text is cached across handlers — a bare handler would leak the full message (ADR-0020).
    configure_logging(Settings(data_dir=tmp_path))
    assert all(isinstance(h.formatter, SafeFormatter) for h in logging.getLogger().handlers)


def test_rotation_bounds_disk_growth(tmp_path: Path, _isolate_root_logging: None) -> None:
    configure_logging(Settings(data_dir=tmp_path))
    log = logging.getLogger("ghirbal.rotate")
    for _ in range(12000):  # each line is capped ~2 KB -> ~24 MB raw, forcing the cap to evict
        log.info("event=spam filler=%s", "y" * 3000)
    for handler in logging.getLogger().handlers:
        handler.flush()
    files = list((tmp_path / "logs").glob("ghirbal.log*"))
    assert 0 < len(files) <= 4  # main + at most 3 backups
    assert sum(f.stat().st_size for f in files) <= 5_000_000 * 4 + 100_000  # ~20 MB hard cap


def test_formatter_escapes_unicode_line_separators() -> None:
    # NEL / LS / PS split str.splitlines() and render as newlines in editors — a forged-line
    # vector for the attacker-influenced route=/ext= fields. Escaped, so the line stays single.
    for sep in ("\x85", "\u2028", "\u2029"):
        out = SafeFormatter("%(message)s").format(_record(f"a{sep}FORGED event=rubric_approved"))
        assert len(out.splitlines()) == 1, f"{sep!r} forged a line break"
    # a bidi override (U+202E) that could visually reorder a line is neutralized too
    reordered = SafeFormatter("%(message)s").format(_record("status=200" + "\u202e" + "004"))
    assert "\u202e" not in reordered
