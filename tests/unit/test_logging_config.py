"""The logging sink is PII-safe by construction, local, and bounded (ADR-0020, R-PII-1/R-OBS-1)."""

from __future__ import annotations

import logging
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from ghirbal.bootstrap.logging_config import (
    CorrelationFilter,
    NamespaceFilter,
    ResilientRotatingFileHandler,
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
    assert "ResilientRotatingFileHandler" in kinds  # bounded AND loud on failure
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
    for _ in range(40000):  # ~360 B/line after the per-arg cap -> ~14 MB raw, forcing eviction
        log.info("event=spam filler=%s", "y" * 3000)
    for handler in logging.getLogger().handlers:
        handler.flush()
    files = list((tmp_path / "logs").glob("ghirbal.log*"))
    assert 1 < len(files) <= 4  # rotation ACTUALLY happened: main + at most 3 backups
    assert sum(f.stat().st_size for f in files) <= 5_000_000 * 4 + 100_000  # ~20 MB hard cap
    # ...and the newest record is still on disk. The old assertion (`0 < len(files) <= 4`) was
    # satisfied by a BROKEN run too — 2 files with 97% of records dropped (red-team).
    assert "event=spam" in (tmp_path / "logs" / "ghirbal.log").read_text(encoding="utf-8")


def test_formatter_escapes_unicode_line_separators() -> None:
    # NEL / LS / PS split str.splitlines() and render as newlines in editors — a forged-line
    # vector for the attacker-influenced route=/ext= fields. Escaped, so the line stays single.
    for sep in ("\x85", "\u2028", "\u2029"):
        out = SafeFormatter("%(message)s").format(_record(f"a{sep}FORGED event=rubric_approved"))
        assert len(out.splitlines()) == 1, f"{sep!r} forged a line break"
    # a bidi override (U+202E) that could visually reorder a line is neutralized too
    reordered = SafeFormatter("%(message)s").format(_record("status=200" + "\u202e" + "004"))
    assert "\u202e" not in reordered


def test_a_long_argument_cannot_push_the_fields_after_it_off_the_line() -> None:
    # Red-team, PROVEN: an uncredentialed cross-origin `GET /static/<2400 A's>` produced an ERROR
    # line truncated mid-route — no status=, no duration_ms=, no exc_type/frames — and 2015 bytes
    # per request, a ~10x flood of the bounded log that evicts the INV-8 approval record. Capping
    # only the ASSEMBLED line could not prevent that; the bound has to be per ARGUMENT.
    out = SafeFormatter("%(message)s").format(
        logging.LogRecord(
            "ghirbal.t",
            logging.ERROR,
            "f.py",
            1,
            "event=request_failed route=%s status=%s duration_ms=%s",
            ("/static/" + "A" * 4000, 500, 12),
            None,
        )
    )
    assert "status=500" in out and "duration_ms=12" in out  # the diagnostics survived
    assert "arglen=4008" in out  # ...and the cut is declared, never silently passed off as whole
    assert len(out) < 400


@pytest.mark.skipif(sys.platform != "win32", reason="a POSIX reader does not block rename")
def test_rotation_survives_a_reader_lock_without_destroying_history(
    tmp_path: Path, _isolate_root_logging: None, capsys: pytest.CaptureFixture[str]
) -> None:
    # THE red-team break, reproduced on Windows: an ordinary reader (a `Get-Content -Wait` tail, an
    # AV scan, a backup agent, the operator opening the file) holds ghirbal.log without
    # FILE_SHARE_DELETE, so os.rename fails. The stdlib handler then dropped 485 of 500 records in
    # total silence AND cascade-deleted backups on every retry (4 files -> 2, 64% of retained
    # records destroyed) — taking the INV-8 rubric_approved line and the INV-4 needs_review
    # WARNINGs with them, records that live ONLY in this file.
    configure_logging(Settings(data_dir=tmp_path))
    logs = tmp_path / "logs"
    handler = next(
        h for h in logging.getLogger().handlers if isinstance(h, ResilientRotatingFileHandler)
    )
    handler.maxBytes = 2000
    log = logging.getLogger("ghirbal.rot")
    for i in range(40):
        log.warning("event=warm i=%s", i)
    handler.flush()
    before = len(list(logs.glob("ghirbal.log*")))

    with (logs / "ghirbal.log").open("rb"):  # a plain reader — no exotic sharing flags
        for i in range(40):
            log.warning("event=locked i=%s", i)
        handler.flush()

    after = sorted(logs.glob("ghirbal.log*"))
    written = "".join(p.read_text(encoding="utf-8", errors="replace") for p in after)
    assert "event=locked i=39" in written  # the newest record REACHED disk
    assert len(after) >= before  # retained history was not cascade-deleted
    assert "log_sink_degraded" in capsys.readouterr().err  # and it never failed in silence


def test_a_dead_log_file_is_reported_not_swallowed(
    tmp_path: Path, _isolate_root_logging: None, capsys: pytest.CaptureFixture[str]
) -> None:
    # delay=True defers the first open to the first record, so an unopenable sink (a directory
    # squatting the path, a deny-write ACL, a full disk) surfaced NOWHERE: configure_logging
    # returned fine and every record after it was silently discarded — including the
    # event=startup_failed line the bounded file exists to give a stuck recruiter (red-team).
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "ghirbal.log").mkdir()  # a directory squats on the log FILE path
    configure_logging(Settings(data_dir=tmp_path))
    assert logging.getLogger().handlers  # stderr logging still installed
    # ...and the REPORT this test is named for. Asserting only that handlers exist passed with the
    # report deleted (mutation audit P53) — the test checked everything except its own subject.
    assert "log_file_unavailable" in capsys.readouterr().err


def test_an_emit_failure_reaches_stderr_instead_of_being_dropped(
    tmp_path: Path, _isolate_root_logging: None, capsys: pytest.CaptureFixture[str]
) -> None:
    # raiseExceptions=False makes the stdlib's handleError a NO-OP, which is how 485 of 500 records
    # were dropped in total silence (red-team, MEASURED). The rotate() half of the fix is covered
    # above; the emit half was covered nowhere, so gutting handleError back to a no-op was green.
    configure_logging(Settings(data_dir=tmp_path))
    handler = next(
        h for h in logging.getLogger().handlers if isinstance(h, ResilientRotatingFileHandler)
    )
    log = logging.getLogger("ghirbal.emit")
    log.warning("event=open_the_sink")  # delay=True: the first record is what opens the file
    assert handler.stream is not None
    handler.stream.close()  # the handle dies under us — an ejected data_dir, an AV quarantine
    capsys.readouterr()
    log.warning("event=after_the_handle_died")
    assert "log_sink_degraded" in capsys.readouterr().err


def test_the_sink_self_heals_a_vanished_log_directory(
    tmp_path: Path, _isolate_root_logging: None
) -> None:
    # The mkdir runs once, at startup. A cleanup tool or an unmounted data_dir used to kill file
    # logging permanently and silently for the rest of the run.
    configure_logging(Settings(data_dir=tmp_path))
    log = logging.getLogger("ghirbal.heal")
    log.warning("event=before")
    for handler in logging.getLogger().handlers:
        handler.close()
    for leftover in (tmp_path / "logs").glob("*"):
        leftover.unlink()
    (tmp_path / "logs").rmdir()

    log.warning("event=after_the_directory_vanished")
    for handler in logging.getLogger().handlers:
        handler.flush()
    assert "event=after_the_directory_vanished" in (tmp_path / "logs" / "ghirbal.log").read_text(
        encoding="utf-8"
    )


def test_raise_exceptions_is_pinned_off(tmp_path: Path, _isolate_root_logging: None) -> None:
    # Unpinned: with the flag at its default True, any %-format mismatch makes CPython print
    # "--- Logging error ---" plus the record's RAW args to stderr, bypassing SafeFormatter's
    # escaping and caps entirely — the one channel the whole ADR-0020 sink design closes.
    logging.raiseExceptions = True
    configure_logging(Settings(data_dir=tmp_path))
    assert logging.raiseExceptions is False


def test_the_chained_cause_type_and_frames_survive_while_messages_do_not() -> None:
    # R-ARCH-2 makes every adapter re-raise a typed port error `from` the library exception, so the
    # informative type is ALWAYS the cause: disk-full, database-locked and database-corrupt all
    # emitted the SAME bytes, three operationally opposite faults (red-team). Types and source
    # positions can carry no CV byte — the same rationale ADR-0020 already uses for frames.
    fmt = SafeFormatter("%(message)s")
    lines: list[str] = []
    for message in ("database or disk is full", "database is locked", "disk image is malformed"):
        try:
            try:
                raise sqlite3.OperationalError(message)
            except sqlite3.OperationalError as cause:
                raise RuntimeError("wrapped_cv_secret") from cause
        except RuntimeError:
            lines.append(fmt.format(_record("event=storage_fault", exc_info=sys.exc_info())))
    for line in lines:
        assert "cause_type=OperationalError" in line
        assert "cause_frames=" in line
        for message in ("disk is full", "is locked", "malformed", "wrapped_cv_secret"):
            assert message not in line  # every MESSAGE is still stripped (R-PII-1)
    # The three faults are raised from the same source lines here, so they render identically —
    # what changed is that the CAUSE's type is now on the line at all; in the repository the three
    # arrive as different sqlite3 types/frames and are therefore finally told apart.
    assert len(set(lines)) == 1


def _startup_line(data_dir: object) -> str:
    """composition.py's real startup record, whose data_dir argument is a Path, not a str."""
    return SafeFormatter("%(message)s").format(
        logging.LogRecord(
            "ghirbal.t",
            logging.INFO,
            "f.py",
            1,
            "event=startup data_dir=%s model_context_size=%s inference_timeout_seconds=%s",
            (data_dir, 32768, 120.0),
            None,
        )
    )


def test_the_arg_cap_bounds_what_a_value_RENDERS_to_not_just_str_instances() -> None:
    # The per-arg cap only tested `isinstance(arg, str)`, and composition's own startup line logs
    # settings.data_dir — a Path. MEASURED with this exact shape: a 4000-char data_dir as a Path
    # produced a 2014-char line ending "...truncated=1" with BOTH trailing fields destroyed, while
    # the identical value as a str capped cleanly. A sink guarantee must not depend on the type a
    # call site happens to pass (R-OBS-1).
    long_dir = "C:/" + "d" * 4000
    line = _startup_line(Path(long_dir))
    assert "model_context_size=32768" in line  # the fields AFTER the flood survived
    assert "inference_timeout_seconds=120.0" in line
    assert "truncated=1" not in line and "arglen=" in line
    assert len(line) < 400
    # Numbers are left alone, so %d/%.1f keep working, and a short value renders unchanged.
    short = _startup_line(Path("C:/Ghirbal"))
    assert f"data_dir={Path('C:/Ghirbal')}" in short
    assert "arglen=" not in short


def test_the_arg_cap_also_covers_the_mapping_call_shape() -> None:
    # `logger.info("%(v)s", {...})` is the other shape logging accepts; skipping it made the cap a
    # property of today's call sites rather than of the sink.
    line = SafeFormatter("%(message)s").format(
        logging.LogRecord(
            "ghirbal.t",
            logging.INFO,
            "f.py",
            1,
            "v=%(v)s end=%(end)s",
            {"v": "z" * 4000, "end": 1},
            None,
        )
    )
    assert "end=1" in line and "arglen=4000" in line and "truncated=1" not in line


def test_the_sqlite_error_code_tells_two_same_class_faults_apart(tmp_path: Path) -> None:
    # The cause-walk alone did not deliver what it was filed for: sqlite3 uses ONE class
    # (OperationalError) for disk-full, locked and corrupt, and R-ARCH-2 wraps them all at the same
    # site, so the lines stayed byte-identical. `sqlite_errorname` is the field that separates them
    # — an enum NAME, so it carries no CV byte, the same rationale ADR-0020 uses for frames.
    fmt = SafeFormatter("%(message)s")
    db = tmp_path / "ro.db"
    sqlite3.connect(db).execute("create table t(x)")
    readonly = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    faults = (
        ("bogus sql", sqlite3.connect(":memory:")),
        ("insert into t values (1)", readonly),
    )
    lines: list[str] = []
    for statement, connection in faults:
        try:
            try:
                connection.execute(statement)
            except sqlite3.OperationalError as cause:
                raise RuntimeError("wrapped_cv_secret") from cause
        except RuntimeError:
            lines.append(fmt.format(_record("event=storage_fault", exc_info=sys.exc_info())))
    assert "cause_code=SQLITE_ERROR" in lines[0]
    assert "cause_code=SQLITE_READONLY" in lines[1]
    assert all("cause_type=OperationalError" in line for line in lines)  # SAME class, both times
    assert all("wrapped_cv_secret" not in line for line in lines)  # messages still stripped
    # A cause with no sqlite code claims none — nothing measured, nothing stamped (INV-4).
    try:
        try:
            raise ValueError("boom")
        except ValueError as cause:
            raise RuntimeError("wrapped") from cause
    except RuntimeError:
        assert "cause_code=" not in fmt.format(_record("e", exc_info=sys.exc_info()))
