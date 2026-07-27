"""The JS tier must fail closed when its glob matches nothing (ADR-0018, INV-4).

``node --test`` exits 0 on a zero-match glob, so a green check and a switched-off suite are the
same observation. This guard restores the fail-closed standard the four Python guards already hold.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_js_tests.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_js_tests", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MOD = _load()


def test_a_missing_or_renamed_tests_dir_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(_MOD, "JS_TESTS_DIR", tmp_path / "renamed_js")
    assert _MOD.main() == 1


def test_an_empty_tests_dir_fails_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # The measured red-team case: `node --test "tests/js/**/*.test.mjs"` printed "tests 0" and
    # exited 0 against an empty dir — indistinguishable from the 90-test run.
    (tmp_path / "js").mkdir()
    monkeypatch.setattr(_MOD, "JS_TESTS_DIR", tmp_path / "js")
    assert _MOD.main() == 1


def test_a_renamed_convention_fails_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Files exist but none matches *.test.mjs (a `.spec.mjs` convention change) — still nothing run.
    js = tmp_path / "js"
    js.mkdir()
    (js / "reducer.spec.mjs").write_text("// tests\n", encoding="utf-8")
    monkeypatch.setattr(_MOD, "JS_TESTS_DIR", js)
    assert _MOD.main() == 1


def test_nested_test_files_are_discovered(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Asserts the `**/` glob, which is what this test is named for. It deliberately does NOT assert
    # main() == 0: the guard now ratchets the discovered count against a committed floor, so a
    # one-file tmp tree is (correctly) a COLLAPSED scope, and an exit-code assertion here would
    # pass for whichever reason happened to fire — the "green for the wrong reason" shape the
    # mutation audit found next door in test_check_file_length.py.
    js = tmp_path / "js"
    (js / "wizard").mkdir(parents=True)
    (js / "wizard" / "reducer.test.mjs").write_text("test('x', () => {});\n", encoding="utf-8")
    monkeypatch.setattr(_MOD, "JS_TESTS_DIR", js)
    assert [p.name for p in _MOD.discovered()] == ["reducer.test.mjs"]
    assert _MOD.declared_tests(_MOD.discovered()) == 1


def test_the_real_js_suite_is_discovered() -> None:
    assert _MOD.main() == 0 and len(_MOD.discovered()) >= 1
