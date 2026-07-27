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


def test_taint_flags_a_denylisted_value_aliased_into_a_fresh_local() -> None:
    # 017: the one-hop rename bypass — copy content into a fresh (undenied) name, then log it.
    # Taint now propagates through a direct same-scope alias, so the fresh name is caught too.
    for bad in (
        "p = premise\nlogger.info('ctx=%s', p)\n",  # bare denied name
        "p = notes.text\nlogger.info('ctx=%s', p)\n",  # denied .attr
        "p = payload[0]\nlogger.info('ctx=%s', p)\n",  # subscript of a denied container
        "q = premise\nr = q\nlogger.info('ctx=%s', r)\n",  # multi-hop alias chain
        "p: str = premise\nlogger.info('ctx=%s', p)\n",  # annotated assignment
    ):
        assert scan_source(bad, "x.py"), f"should flag: {bad!r}"


def test_taint_does_not_flag_a_safe_scalar_derived_from_content() -> None:
    # 017 precision: the BLESSED pattern (logging_config.py) — derive a safe scalar on its own line,
    # then log it. A reduction (len/rsplit/type) is NOT an alias, so the derived name stays clean.
    for ok in (
        "size = len(payload)\nlogger.info('size=%s', size)\n",
        "ext = filename.rsplit('.', 1)[-1]\nlogger.info('ext=%s', ext)\n",
        "n = len(blocks)\nlogger.info('n=%s', n)\n",
        "name = type(exc).__name__\nlogger.info('t=%s', name)\n",
    ):
        assert scan_source(ok, "x.py") == [], f"should NOT flag: {ok!r}"


def test_taint_is_isolated_per_function_scope() -> None:
    # 017: a tainted 'p' in one function must not taint a same-named 'p' in another. If scopes were
    # pooled, b's clean 'p' would falsely flag; isolation keeps it green.
    src = (
        "def a():\n"
        "    p = premise\n"
        "    return p\n"
        "def b():\n"
        "    p = clean()\n"
        "    logger.info('ctx=%s', p)\n"
    )
    assert scan_source(src, "x.py") == []


def test_taint_does_not_cross_a_function_return_documented_residual() -> None:
    # 017 honest limit: content laundered through a helper's return value is NOT tracked. Pinned
    # here so the documented residual is intentional, not an accident (bar-raiser, not a guarantee).
    src = (
        "def get():\n    return premise\ndef use():\n    x = get()\n    logger.info('ctx=%s', x)\n"
    )
    assert scan_source(src, "x.py") == []


def test_taint_flags_a_denylisted_alias_logged_inside_a_function() -> None:
    # Coverage that log calls INSIDE a function body (a new scope) are still taint-checked.
    src = "def handler():\n    p = premise\n    logger.warning('ctx=%s', p)\n"
    assert scan_source(src, "x.py")


def test_taint_follows_augmented_assignment_of_denied_content() -> None:
    # 017: `q += premise` folds CV content into q; q must be tainted (a plain-Assign-only model
    # would launder it). A numeric accumulator built from a reduction stays clean (Call RHS).
    assert scan_source("q = ''\nq += premise\nlogger.info('ctx=%s', q)\n", "x.py")
    ok = "total = 0\ntotal += len(payload)\nlogger.info('total=%s', total)\n"
    assert scan_source(ok, "x.py") == []


def test_flags_a_bare_content_bearing_aggregate() -> None:
    # Red-team (PROVEN): the denylist named content FIELDS, so logging the OBJECT that CARRIES them
    # was invisible — `logger.info("sc=%s", scorecard)` wrote evidence_quotes (the applicant's own
    # words, a name and a phone number) into logs/ghirbal.log through the default dataclass repr.
    for bad in (
        'logger.info("sc=%s", scorecard)',
        'logger.info("r=%r", rubric)',
        'logger.info("b=%s", block)',
        'logger.warning("d=%s", document)',
        'logger.info("x=%s", self.result)',
    ):
        assert scan_source(bad, "x.py"), f"should flag: {bad!r}"
    # ...while a PROJECTION off an aggregate is the blessed safe-scalar pattern and stays green.
    for ok in (
        'logger.warning("rubric_version=%s", rubric.version)',
        'logger.info("pct=%s", card.coverage.percent)',
        'logger.info("done=%s", len(items))',
    ):
        assert scan_source(ok, "x.py") == [], f"should NOT flag: {ok!r}"


def test_flags_every_shape_of_a_bounded_exception_message() -> None:
    # Red-team (PROVEN): the check matched only a top-level Name or str()/repr() call, so the three
    # most idiomatic ways to BOUND a message before logging it all passed — and bounding is exactly
    # the safety instinct a contributor has. The sink does not strip a %-arg.
    for bad in (
        'logger.error("d=%s", str(exc)[:200])',
        'logger.error("d=%s", f"{exc}")',
        'logger.error("d=%s", exc.args[0])',
        'logger.error("d=%s", "%s" % exc)',
        'logger.error("d=%s", list(err.args))',
    ):
        assert scan_source(bad, "x.py"), f"should flag: {bad!r}"


def test_the_exception_name_comes_from_the_handler_not_a_fixed_list() -> None:
    # Red-team on the fix: making the shapes structural left the NAMES a hardcoded four, and `e` —
    # the commonest binding in Python — was not among them, so a one-character rename walked every
    # shape above straight past the guard. The names are now derived from the module's own
    # `except ... as <name>` clauses, which is exact rather than a longer guess (R-PII-1).
    for bad in (
        'try:\n    f()\nexcept ValueError as e:\n    logger.error("d=%s", str(e)[:200])',
        'try:\n    f()\nexcept ValueError as e:\n    logger.error("d=%s", f"{e}")',
        'try:\n    f()\nexcept OSError as oserr:\n    logger.warning("d=%s", oserr.args[0])',
    ):
        assert scan_source(bad, "x.py"), f"should flag: {bad!r}"
    # ...and a module that binds no handler name must not start flagging its own loop variables.
    ok = 'for e in events:\n    logger.info("n=%s", e)'
    assert scan_source(ok, "x.py") == [], f"should NOT flag: {ok!r}"


def test_a_logger_bound_to_any_name_is_still_inspected() -> None:
    # Red-team (PROVEN): the receiver test was a five-NAME allowlist, so `lg = getLogger(__name__)`
    # made the guard skip the call entirely while the sink still wrote it — the one shape where
    # NEITHER layer fires. Receivers now come from the binding, not from a naming convention.
    for bad in (
        'lg = logging.getLogger(__name__)\nlg.info("cv=%s", text)',
        'LOG = logging.getLogger(__name__)\nLOG.warning("p=%s", premise)',
        'audit_log = logging.getLogger("ghirbal.audit")\naudit_log.info("h=%s", hypothesis)',
        'self._audit = logging.getLogger("x")\nself._audit.info("p=%s", premise)',
    ):
        assert scan_source(bad, "x.py"), f"should flag: {bad!r}"


@pytest.mark.parametrize("kwarg", ["extra", "detail", "context", "payload", "msg", "note"])
def test_a_keyword_argument_is_judged_exactly_like_a_positional_one(kwarg: str) -> None:
    # Mutation audit (UNGUARDED): dropping the keywords from `value_args` left ALL 20 tests green,
    # because every one of them used positional args and the only kwarg cases in the suite were the
    # two the sink strips. The mutant let `logger.info("x", extra=scorecard)` through — the whole
    # scorecard repr, i.e. the applicant's own words, a name and a phone number (R-PII-1).
    # Parametrized over ARBITRARY kwarg names on purpose: the rule is "a value is a value, however
    # it is passed", not "these particular keywords are watched".
    assert scan_source(f'logger.info("x=%s", {kwarg}=scorecard)', "x.py"), f"{kwarg}= is a value"
    assert scan_source(f'logger.info("x=%s", {kwarg}=cv.data)', "x.py")
    handler = f'try:\n    f()\nexcept ValueError as e:\n    logger.error("x", {kwarg}=str(e))'
    assert scan_source(handler, "x.py"), f"a bounded exception under {kwarg}= must be judged"


@pytest.mark.parametrize("kwarg", sorted(_MOD._SINK_STRIPPED_KWARGS))
def test_the_kwargs_the_sink_strips_stay_exempt(kwarg: str) -> None:
    # The other half of the same split, enumerated from the guard's own set so the two cannot
    # drift: these ARE neutralised by SafeFormatter/NamespaceFilter, so flagging them would make
    # the guard noisy and get it disarmed (ADR-0020, ADR-0025 precision-first).
    assert scan_source(f'logger.exception("boom", {kwarg}=exc)', "x.py") == []


def test_main_fails_closed_when_it_recognised_no_log_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Red-team: main() counted FILES, so "scanned 78 files, 0 offenses" read identically whether it
    # inspected 62 log calls or none at all. A rename of every receiver must be loud (INV-4).
    src = tmp_path / "ghirbal"
    src.mkdir()
    (src / "quiet.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(_MOD, "SRC", src)
    assert _MOD.main() == 1


def test_main_fails_closed_on_a_PARTIAL_collapse_not_only_a_total_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # `log_calls == 0` closed the total case and left the partial one wide open: a rename of MOST
    # receivers (74 recognised calls down to 3) read exactly like a healthy run. The committed floor
    # is what makes a shrunken scope loud (INV-4).
    src = tmp_path / "ghirbal"
    src.mkdir()
    (src / "one.py").write_text('logger.info("event=x id=%s", sid)\n', encoding="utf-8")
    monkeypatch.setattr(_MOD, "SRC", src)
    assert _MOD.main() == 1
    monkeypatch.setattr(_MOD, "SCOPE_FLOOR", 1)
    assert _MOD.main() == 0  # ...and it is the FLOOR that fired, not a leak in the sample above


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
