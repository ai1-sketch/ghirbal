"""Every guard in scripts/ must fail closed on a collapsed scope — as a FAMILY, not one by one.

The audit's finding was not "this guard forgot to fail closed". It was that four guards each
re-invented the rule and each got a different half of it wrong: check_core_purity refused a zero
scan but passed a PARTIAL one until it was fixed, check_no_score_prompts printed NOTHING on success
so a shrinking scope was invisible, check_js_tests checked non-zero so a 10 -> 1 file collapse read
as healthy, check_file_length's own test passed for the wrong reason. Fixing them one at a time is
what produced four different half-right implementations in the first place.

So the rule is enforced over the DIRECTORY: every ``scripts/check_*.py`` must declare a committed
floor (``SCOPE_FLOOR``) or state in writing why it has no scope to ratchet
(``SCOPE_EXEMPT_REASON``), must route its success path through ``scripts/_gate.report``, and must be
inventoried in gates.toml so something actually runs it. The next guard someone writes is covered
the day the file appears — which is the only property that makes this a closure and not a patch.
"""

from __future__ import annotations

import importlib.util
import tomllib
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS = _ROOT / "scripts"
_GUARDS = sorted(_SCRIPTS.glob("check_*.py"))
_GUARD_IDS = [path.stem for path in _GUARDS]
_GATE_ROWS = tomllib.loads((_ROOT / "gates.toml").read_text(encoding="utf-8"))["gate"]


def _load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_GATE = _load(_SCRIPTS / "_gate.py")


def test_the_family_is_not_empty() -> None:
    # This file's own fail-closed: a glob that matched nothing would make every parametrized test
    # below vacuously green — the exact defect the family is being tested for (INV-4).
    assert len(_GUARDS) >= 6, f"only {len(_GUARDS)} guards found under {_SCRIPTS}"


@pytest.mark.parametrize("path", _GUARDS, ids=_GUARD_IDS)
def test_every_guard_declares_a_floor_or_a_written_exemption(path: Path) -> None:
    module = _load(path)
    floor = getattr(module, "SCOPE_FLOOR", None)
    reason = getattr(module, "SCOPE_EXEMPT_REASON", "")
    if floor is None:
        assert isinstance(reason, str) and reason.strip(), (
            f"{path.name} declares neither SCOPE_FLOOR nor SCOPE_EXEMPT_REASON. A guard with no "
            "committed floor cannot tell a healthy run from a scope that silently collapsed "
            "(measured: 10 test files -> 1 still exited 0). Declare one or write down why."
        )
        return
    assert isinstance(floor, int) and floor > 0, f"{path.name}: SCOPE_FLOOR={floor!r}"


@pytest.mark.parametrize("path", _GUARDS, ids=_GUARD_IDS)
def test_every_guard_reports_through_the_shared_fail_closed(path: Path) -> None:
    module = _load(path)
    if getattr(module, "SCOPE_FLOOR", None) is None:
        pytest.skip("no scope to ratchet; the exemption is asserted above")
    source = path.read_text(encoding="utf-8")
    assert "from _gate import report" in source and "report(" in source, (
        f"{path.name} has a floor but does not route its success path through _gate.report — that "
        "is how four guards ended up with four different half-right fail-closed rules."
    )


# How many units each guard actually inspects on the REAL tree. The coverage test below asserts
# these keys are exactly the guards that declare a floor, so a new guard cannot land with a floor
# nobody measures — the same "the two enumerations cannot drift" shape as the resolver probes.
_MEASURE: dict[str, Callable[[ModuleType], int]] = {
    "check_core_purity": lambda m: len(m._core_files()),
    "check_file_length": lambda m: sum(
        1
        for path, rel in m._tracked_files()
        if not m._is_exempt(path, rel) and not m._is_binary(path)
    ),
    "check_hooks_installed": lambda m: len(m._REQUIRED_HOOKS),
    "check_js_tests": lambda m: len(m.discovered()),
    "check_no_cv_in_logs": lambda m: sum(
        m.scan_module(path.read_text(encoding="utf-8"), str(path))[1]
        for path in m.SRC.rglob("*.py")
    ),
    "check_no_score_prompts": lambda m: sum(1 for p in m.PROMPTS_DIR.rglob("*") if p.is_file()),
}
_FLOOR_BAND = 0.75  # a floor below three quarters of reality has stopped ratcheting anything


@pytest.mark.parametrize("path", _GUARDS, ids=_GUARD_IDS)
def test_every_floor_still_tracks_the_scope_it_ratchets(path: Path) -> None:
    # MUTATION-VERIFIED GAP, now closed: lowering check_js_tests' SCOPE_FLOOR from 10 to 1 restored
    # the exact "non-zero is enough" hole the floor replaced, and the whole suite stayed green — a
    # ratchet nothing measures is a constant. The band refuses a floor that has drifted far below
    # what the guard really inspects, while leaving room to ADD files without a chore.
    module = _load(path)
    floor = getattr(module, "SCOPE_FLOOR", None)
    if floor is None:
        pytest.skip("declared as having no scope to ratchet")
    measured = _MEASURE[path.stem](module)
    assert measured >= floor >= measured * _FLOOR_BAND, (
        f"{path.name}: floor {floor} against {measured} real units. Above the measurement means "
        "the gate can never pass; far below it means the floor stopped ratcheting."
    )


def test_every_floor_has_a_measurement() -> None:
    with_floor = {path.stem for path in _GUARDS if getattr(_load(path), "SCOPE_FLOOR", None)}
    assert set(_MEASURE) == with_floor


def test_the_js_case_count_floor_also_tracks_the_real_suite() -> None:
    # The second JS ratchet: files can hold fewer tests than they used to, so the CASE count has its
    # own floor. It is compared against node's own `tests N` line, equal at 90 when committed.
    guard = _load(_SCRIPTS / "check_js_tests.py")
    cases = guard.declared_tests(guard.discovered())
    assert cases >= guard.MIN_JS_TESTS >= cases * _FLOOR_BAND


def test_the_shared_report_is_a_floor_not_a_zero_check() -> None:
    # The behaviour every guard now inherits, pinned once: a PARTIAL scope is refused, not just an
    # empty one. This is the assertion that dies if `report` is weakened back to `if scanned == 0`.
    assert _GATE.report(0, 4, "things") == 1
    assert _GATE.report(3, 4, "things") == 1  # the partial case — the half that was missing
    assert _GATE.report(4, 4, "things") == 0
    assert _GATE.report(9, 4, "things") == 0


@pytest.mark.parametrize("path", _GUARDS, ids=_GUARD_IDS)
def test_every_guard_is_inventoried_in_gates_toml(path: Path) -> None:
    # A guard nothing runs is prose. The inventory is what binds a script to a runner, and this is
    # its reverse direction: adding scripts/check_new_thing.py without wiring it is a red gate.
    declared = {row.get("script", "") for row in _GATE_ROWS}
    assert f"scripts/{path.name}" in declared, (
        f"scripts/{path.name} is not in gates.toml — nothing states which runner executes it"
    )


def test_the_skip_bypass_is_refused_rather_than_only_documented() -> None:
    # C01: the honest-limits sentence named `--no-verify` and missed `SKIP=`, which disables
    # INDIVIDUAL hooks while pre-commit still reports green for the rest. Naming it in prose is not
    # enforcement; this is the executable half (its own limit — it cannot see its own name in SKIP —
    # is stated in the script).
    guard = _load(_SCRIPTS / "check_no_skipped_hooks.py")
    assert guard.skipped_hooks() == [] or guard.main() == 1
    assert "SKIP" in (_SCRIPTS / "check_hooks_installed.py").read_text(encoding="utf-8")


def test_the_arming_check_is_not_exempted_by_a_bare_env_var(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # MEASURED: `CI=1` returned 0 and the checkout was silently back to "no enforcement at all" —
    # while the exemption's stated substitute, ci.yml, had never run once because this repo has no
    # remote. The exemption now needs EVIDENCE that the substitute exists.
    guard = _load(_SCRIPTS / "check_hooks_installed.py")
    unarmed = tmp_path / ".git" / "hooks"
    unarmed.mkdir(parents=True)
    monkeypatch.setenv("CI", "1")
    monkeypatch.setattr(guard, "remotes", list)
    monkeypatch.setattr(guard, "hooks_dir", lambda: unarmed)
    assert guard.main() == 1  # no remote => CI is not the gate => the local hooks are required
    monkeypatch.setattr(guard, "remotes", lambda: ["origin"])
    assert guard.main() == 0  # with a real remote the workflow IS the gate, and it says so


def test_a_sham_hook_that_merely_mentions_pre_commit_is_reported_missing(tmp_path: Path) -> None:
    # MEASURED: the marker was the bare substring "pre-commit", so a two-line sham whose whole body
    # was `# I disabled pre-commit locally because it is slow` + `exit 0` was reported ARMED, making
    # `git config core.hooksPath <sham>` a complete, silent, one-command disarm of the entire gate.
    guard = _load(_SCRIPTS / "check_hooks_installed.py")
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    sham = "#!/bin/sh\n# I disabled pre-commit locally because it is slow\nexit 0\n"
    for name in ("pre-commit", "pre-push"):
        (hooks / name).write_text(sham, encoding="utf-8")
    assert guard.missing_hooks(hooks) == ["pre-commit", "pre-push"]
    for name in ("pre-commit", "pre-push"):
        (hooks / name).write_text(f"#!/usr/bin/env bash\n# {guard._MARKER}\n", encoding="utf-8")
    assert guard.missing_hooks(hooks) == []
