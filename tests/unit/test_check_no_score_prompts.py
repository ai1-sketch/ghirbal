"""The no-score-prompt gate: fail closed when the prompt assets are missing/empty (INV-2, 025).

The four model prompts are a REQUIRED asset. A guard that scans zero prompts but returns 0 (green)
re-creates the toothless check it exists to be, so a moved/emptied prompts dir must FAIL (INV-4).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_no_score_prompts.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_no_score_prompts", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MOD = _load()


def test_main_fails_closed_when_the_prompts_dir_is_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A missing dir is a broken checkout / moved asset, not "nothing to check" — fail, never green.
    monkeypatch.setattr(_MOD, "PROMPTS_DIR", tmp_path / "gone_prompts")
    assert _MOD.main() == 1


def test_main_fails_closed_when_the_dir_holds_no_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The dir exists but every prompt was deleted/renamed -> the guard verified nothing (INV-4).
    empty = tmp_path / "prompts"
    empty.mkdir()
    monkeypatch.setattr(_MOD, "PROMPTS_DIR", empty)
    assert _MOD.main() == 1


def test_main_passes_on_the_real_prompts_tree() -> None:
    assert _MOD.main() == 0  # the shipped prompts ask the model for no number (INV-2)
