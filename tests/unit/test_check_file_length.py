"""The file-length gate: fail closed when it can enumerate no tracked files (CON-SIZE, 025)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_file_length.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_file_length", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MOD = _load()


def test_main_fails_closed_when_no_tracked_files_are_found(monkeypatch: pytest.MonkeyPatch) -> None:
    # 025: if git returns nothing AND the fs fallback finds nothing (empty index / not-a-repo edge),
    # the guard has verified NOTHING. It must fail closed (INV-4), never return 0.
    monkeypatch.setattr(_MOD, "_tracked_files", lambda: [])
    assert _MOD.main() == 1


def test_main_fails_closed_when_nothing_scannable_was_scanned(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Red-team: tracked files EXISTED but none had a scannable extension, so the guard line-counted
    # zero files and printed nothing at all — a green on an empty scan. A src/ move or an EXTS
    # regression must be loud (INV-4), like the three sibling guards.
    readme = tmp_path / "README.md"
    monkeypatch.setattr(_MOD, "_tracked_files", lambda: [(readme, Path("README.md"))])
    assert _MOD.main() == 1


def test_html_and_css_are_inside_the_cap(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # R-CODE-5 caps a FILE with no extension carve-out, but .html/.css/.cjs/.mts/.jsx were ignored
    # — a 502-line app.html with an inline <script> passed green (red-team). The no-build client's
    # natural growth path is exactly HTML/CSS.
    for name in ("app.html", "app.css", "big.cjs", "big.mts", "big.jsx"):
        oversize = tmp_path / name
        oversize.write_text("x\n" * (_MOD.MAX_LINES + 1), encoding="utf-8")
        monkeypatch.setattr(_MOD, "_tracked_files", lambda p=oversize, n=name: [(p, Path(n))])
        assert _MOD.main() == 1, f"{name} must be capped"


def test_main_passes_on_the_real_tree() -> None:
    assert _MOD.main() == 0  # no shipped tracked source file exceeds the line cap
