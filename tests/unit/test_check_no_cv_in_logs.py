"""The CV-in-logs AST gate: red on real leak shapes, green on clean lazy-% calls (ADR-0020)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_no_cv_in_logs.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_no_cv_in_logs", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MOD = _load()
scan_source = _MOD.scan_source


def test_clean_lazy_percent_call_passes() -> None:
    src = 'logger.info("event=score_done scorecard_id=%s duration_ms=%s", sid, dur)\n'
    assert scan_source(src, "x.py") == []


def test_flags_tainted_argument_name() -> None:
    for bad in (
        'logger.info("event=x %s", block.text)\n',
        'logger.warning("event=x %s", cv.data)\n',
        'logger.info("event=x %s", result.text)\n',  # model output attr
        'logger.info("event=x %s", cv_id)\n',
        'logger.warning("event=x %s", item.error)\n',
    ):
        assert scan_source(bad, "x.py"), f"should flag: {bad!r}"


def test_flags_interpolated_messages() -> None:
    for bad in (
        'logger.info(f"event=x {cvtext}")\n',  # f-string
        'logger.info("event=x " + something)\n',  # concat
        'logger.info("event=x %s" % value)\n',  # pre-%-format
        'logger.info("event=x {}".format(value))\n',  # .format()
    ):
        assert scan_source(bad, "x.py"), f"should flag: {bad!r}"


def test_exception_object_is_allowed() -> None:
    # exc_info is safe — the sink strips the message; only the exception TYPE + frames are logged.
    src = 'logger.error("event=request_failed exc_type=%s", type(exc).__name__, exc_info=True)\n'
    assert scan_source(src, "x.py") == []


def test_non_logger_calls_are_ignored() -> None:
    # A .format()/attr access that is not a logger call must not be flagged.
    assert scan_source('result = "{}".format(cv.data)\n', "x.py") == []
    assert scan_source('other.info("%s", cv.data)\n', "x.py") == []  # receiver is not a logger


def test_flags_bare_exception_or_str_repr_as_positional_arg() -> None:
    # ADR-0020: the sink strips exc_info=, NOT a %-arg -> a bare exc / str(exc) leaks its message.
    for bad in (
        'logger.error("failed: %s", exc)',
        'logger.warning("x %s", err)',
        'logger.error("failed: %s", str(exc))',
        'logger.info("x %s", repr(e))',
    ):
        assert scan_source(bad, "x.py"), f"should flag: {bad!r}"
    assert scan_source('logger.error("t=%s", type(exc).__name__)', "x.py") == []  # safe extractor
    assert scan_source('logger.exception("boom", exc_info=exc)', "x.py") == []  # exc_info is safe


def test_flags_captured_child_output_ring() -> None:
    for bad in (
        'logger.error("tail=%s", self._recent_output())',
        'logger.warning("out=%s", self._output)',
    ):
        assert scan_source(bad, "x.py"), f"should flag: {bad!r}"


def test_main_fails_closed_when_it_scans_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # 025: if src/ghirbal is renamed/moved, rglob yields nothing; a naive guard returns 0 (green)
    # having verified NOTHING -- re-creating the toothless check it exists to be. Fail closed, like
    # check_core_purity (INV-4: no silent green).
    monkeypatch.setattr(_MOD, "SRC", tmp_path / "gone_src")
    assert _MOD.main() == 1


def test_main_passes_on_the_real_source_tree() -> None:
    assert _MOD.main() == 0  # the shipped src/ghirbal has no CV-in-log risk
