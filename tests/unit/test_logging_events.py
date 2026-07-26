"""Fail-closed events are visible with their exact fields (INV-4, ADR-0020)."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from ghirbal import __main__ as entry
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.application.use_cases.score_cv import ParsedCv, score_cv
from ghirbal.bootstrap.settings import Settings
from ghirbal.domain.cv import Block
from ghirbal.domain.errors import RubricNotApproved
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import (
    BlockId,
    RequirementCategory,
    RequirementId,
    RubricVersion,
)

_SCORE_LOGGER = "ghirbal.application.use_cases.score_cv"


@pytest.fixture
def _isolate_root_logging() -> Iterator[None]:
    # configure_logging() clears + replaces the root handlers; restore them so a main() test cannot
    # leak its file/stream handlers into the rest of the suite (mirrors test_logging_config.py).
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


def _rubric(*, approved: bool = True) -> Rubric:
    return Rubric(
        (Requirement(RequirementId("R1"), "python", RequirementCategory.MUST_HAVE),),
        RubricVersion("vX"),
        approved=approved,
    )


def _blocks() -> tuple[Block, ...]:
    return (Block(BlockId("B1"), "Python developer"),)


def test_needs_review_and_unparseable_logged_with_fields(caplog: pytest.LogCaptureFixture) -> None:
    backend = FakeInferenceBackend(canned_text="{}")  # no verdicts -> unassessable -> needs_review
    with caplog.at_level(logging.WARNING, logger=_SCORE_LOGGER):
        score_cv(ParsedCv("cv", _blocks()), _rubric(), backend)
    messages = [r.getMessage() for r in caplog.records]
    assert any(
        "event=needs_review" in m and "rubric_version=vX" in m and "must_have_gap=True" in m
        for m in messages
    )
    assert any("event=model_output_unparseable" in m and "raw_sha8=" in m for m in messages)


def test_rubric_not_approved_logged(caplog: pytest.LogCaptureFixture) -> None:
    with (
        caplog.at_level(logging.WARNING, logger=_SCORE_LOGGER),
        pytest.raises(RubricNotApproved),
    ):
        score_cv(ParsedCv("cv", _blocks()), _rubric(approved=False), FakeInferenceBackend())
    assert any(
        "event=rubric_not_approved rubric_version=vX" in r.getMessage() for r in caplog.records
    )


def test_startup_failure_reaches_the_log_file_then_reraises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _isolate_root_logging: None
) -> None:
    # A fatal startup error must be diagnosable from the bounded local FILE, not only live stderr
    # (F060): log event=startup_failed with the type + frames, never the message, then re-raise.
    settings = Settings(data_dir=tmp_path)  # model_path empty -> no supervisor / llama-server
    monkeypatch.setattr(entry, "load_settings", lambda: settings)

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("cv_secret_that_must_never_reach_the_log")

    monkeypatch.setattr(entry, "build_application", _boom)  # fail after logging is installed

    with pytest.raises(RuntimeError):
        entry.main()  # must NOT swallow the error

    log_text = settings.log_file.read_text(encoding="utf-8") if settings.log_file.exists() else ""
    assert "event=startup_failed" in log_text  # the failure reached the file
    assert "exc_type=RuntimeError" in log_text  # type + frames survive the SafeFormatter (R-PII-1)
    assert "cv_secret_that_must_never_reach_the_log" not in log_text  # the message is stripped
    assert "event=shutdown" in log_text  # the ended run is marked, not silent


def test_a_web_port_collision_reaches_the_log_file_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _isolate_root_logging: None
) -> None:
    # F060's own comment lists "the web port already bound" among the failures it covers — and that
    # was the ONE case it could not see: uvicorn answers a bind failure with sys.exit(3), and
    # SystemExit does not inherit Exception. The most common desktop startup failure left the file
    # showing event=shutdown with no preceding failure, which reads as a CLEAN exit (red-team).
    settings = Settings(data_dir=tmp_path)
    monkeypatch.setattr(entry, "load_settings", lambda: settings)

    def _bind_failure(*_args: object, **_kwargs: object) -> None:
        raise SystemExit(3)  # exactly what uvicorn/server.py does on OSError

    monkeypatch.setattr("uvicorn.run", _bind_failure)
    with pytest.raises(SystemExit):
        entry.main()  # still propagates unchanged: same exit code, same console traceback

    log_text = settings.log_file.read_text(encoding="utf-8")
    assert "event=startup_failed" in log_text
    assert "exc_type=SystemExit" in log_text
    assert "event=shutdown" in log_text


def test_a_failing_shutdown_is_logged_before_it_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _isolate_root_logging: None
) -> None:
    # The shutdown-side twin of event=startup_failed: a raising close() (a disk I/O error on the
    # sqlite WAL — the case the best-effort walk exists for) left a console traceback and a log
    # showing only event=shutdown. Log AND propagate, never swallow (INV-4).
    settings = Settings(data_dir=tmp_path)
    monkeypatch.setattr(entry, "load_settings", lambda: settings)

    class _RaisingApplication:
        api = object()

        def close(self) -> None:
            raise RuntimeError("cv_secret_that_must_never_reach_the_log")

    monkeypatch.setattr(entry, "build_application", lambda *_a, **_k: _RaisingApplication())
    monkeypatch.setattr("uvicorn.run", lambda *_a, **_k: None)
    with pytest.raises(RuntimeError):
        entry.main()

    log_text = settings.log_file.read_text(encoding="utf-8")
    assert "event=shutdown_failed" in log_text
    assert "exc_type=RuntimeError" in log_text
    assert "cv_secret_that_must_never_reach_the_log" not in log_text  # message still stripped


def test_a_config_failure_reaches_the_log_file_even_before_logging_is_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _isolate_root_logging: None
) -> None:
    # Config is the startup failure a non-technical recruiter is MOST likely to hit — a leftover
    # setx variable, a moved model path — and it was the one class that left NOTHING on disk,
    # because load_settings() raises before configure_logging() (red-team). The fallback uses the
    # built-in defaults, so the standard app-data log path still receives the record.
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    def _bad_config() -> Settings:
        raise ValueError("unknown GHIRBAL_ environment variable(s): GHIRBAL_PROT")

    monkeypatch.setattr(entry, "load_settings", _bad_config)
    with pytest.raises(ValueError):
        entry.main()  # still propagates unchanged

    log_text = (tmp_path / "Ghirbal" / "logs" / "ghirbal.log").read_text(encoding="utf-8")
    assert "event=startup_failed stage=config" in log_text
    assert "exc_type=ValueError" in log_text
    assert "GHIRBAL_PROT" not in log_text  # the message is still stripped (R-PII-1)
