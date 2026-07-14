"""The CV-in-logs AST gate: red on real leak shapes, green on clean lazy-% calls (ADR-0020)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_no_cv_in_logs.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_no_cv_in_logs", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scan_source = _load().scan_source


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
