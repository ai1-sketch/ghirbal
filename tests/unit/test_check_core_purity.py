"""The core-purity gate: green on stdlib+ghirbal imports, red on any adapter dependency (R-ARCH-1).

This guards the guard. The import-linter "Domain is pure" contract is a 4-name blocklist, so a new
dependency (``import httpx`` in the core) sails through CI; this allowlist gate is what holds the
line, so it must be tested for both directions AND for the fail-open trap (scanning nothing).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_core_purity.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_core_purity", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MOD = _load()
foreign_imports = _MOD.foreign_imports


def test_stdlib_ghirbal_and_relative_imports_are_pure() -> None:
    src = (
        "from __future__ import annotations\n"
        "import re\n"
        "from dataclasses import dataclass\n"
        "from ghirbal.domain.rubric import Rubric\n"
        "from . import sibling\n"  # relative, module is None
        "from .cv import Block\n"  # relative WITH a submodule — must stay ghirbal-internal
        "from ..ports.inference import InferenceBackend\n"  # level 2 with a module
    )
    assert foreign_imports(src) == set()


def test_a_foreign_dependency_is_flagged_by_its_root() -> None:
    # httpx is the exact escape the blocklist misses; the framework/adapters too; and a
    # submodule import is judged by its root package, not the leaf.
    src = (
        "import httpx\n"
        "import fastapi\n"
        "from pymupdf import Document\n"
        "from onnxruntime.capi import _pybind_state\n"
    )
    assert foreign_imports(src) == {"httpx", "fastapi", "pymupdf", "onnxruntime"}


def test_a_type_checking_only_import_is_still_judged() -> None:
    # An adapter dependency hidden under TYPE_CHECKING is still a dependency (ast.walk sees it);
    # but the typeshed-only _typeshed stub is a legitimate typing import, not an adapter.
    assert foreign_imports("if TYPE_CHECKING:\n    import httpx\n") == {"httpx"}
    assert foreign_imports("if TYPE_CHECKING:\n    from _typeshed import SupportsRead\n") == set()


def test_a_scan_of_nothing_fails_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # The fail-open trap a red-team caught: if the core dirs are ever renamed/moved, a naive guard
    # scans zero files, prints "pure", and returns 0 — re-creating the toothless contract it kills.
    gone = (tmp_path / "gone_domain", tmp_path / "gone_application")
    monkeypatch.setattr(_MOD, "_CORE_DIRS", gone)
    assert _MOD.main() == 1  # refuses to pass a scan of nothing (INV-4: no silent green)


def test_the_real_core_tree_passes() -> None:
    assert _MOD.main() == 0  # the shipped domain + application are pure
