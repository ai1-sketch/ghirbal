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
forbidden_core_imports = _MOD.forbidden_core_imports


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
    monkeypatch.setattr(_MOD, "_PACKAGE", tmp_path)
    monkeypatch.setattr(_MOD, "_REQUIRED_CORE_DIRS", gone)
    assert _MOD.main() == 1  # refuses to pass a scan of nothing (INV-4: no silent green)


def test_a_PARTIAL_scan_fails_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Red-team: renaming ONLY domain/ left the guard scanning application/ alone and still printing
    # "core is pure" — a 50%-off switch on the loudest fail-closed promise in the repo. Half a scan
    # is not a scan (INV-4).
    (tmp_path / "application").mkdir()
    (tmp_path / "application" / "ok.py").write_text("import json\n", encoding="utf-8")
    monkeypatch.setattr(_MOD, "_PACKAGE", tmp_path)
    monkeypatch.setattr(
        _MOD, "_REQUIRED_CORE_DIRS", (tmp_path / "domain", tmp_path / "application")
    )
    assert _MOD.main() == 1


def test_network_and_subprocess_stdlib_is_forbidden_in_the_core() -> None:
    # 026 (INV-1/R-ARCH-1): the no-network + no-subprocess promise is enforced STATICALLY at the
    # source, not only at test time — the network/subprocess stdlib surface belongs in an adapter.
    src = (
        "import socket\n"
        "import urllib.request\n"
        "from urllib.request import urlopen\n"
        "from urllib import request\n"
        "from http import client\n"
        "import subprocess\n"
    )
    assert forbidden_core_imports(src) == {"socket", "urllib.request", "http", "subprocess"}


def test_pure_string_urllib_parse_is_allowed_in_the_core() -> None:
    # urllib.parse is pure string manipulation (URL parsing), not networking — it must never be
    # banned (it is used legitimately in bootstrap, and a future pure use in the core is fine).
    # Only the forms that bind the LEAF: see the sibling test for the ones that bind the root.
    for ok in (
        "from urllib import parse\n",
        "from urllib.parse import urlparse, quote\n",
        "import urllib.parse as up\n",
    ):
        assert forbidden_core_imports(ok) == set(), f"should allow: {ok!r}"


def test_a_plain_dotted_import_of_a_forbidden_root_is_refused_like_the_bare_one() -> None:
    # Red-team on the fix: closing `import urllib` while leaving `import urllib.parse` open changes
    # nothing — `import a.b` binds `a`, so BOTH hand the module `urllib.request.urlopen` the moment
    # httpx (which the real process always loads) imports that submodule. MEASURED across two
    # modules: urlopen is reachable for `import urllib`, `import urllib.parse` and
    # `import urllib as u`; unreachable for `import urllib.parse as up`. INV-1 / R-ARCH-1.
    for banned in ("import urllib.parse\n", "import urllib.parse as up, urllib\n"):
        assert forbidden_core_imports(banned) != set(), f"should forbid: {banned!r}"
    # An alias on the ROOT still binds a name whose `.request` attribute is the same object.
    assert forbidden_core_imports("import urllib as u\n") == {"urllib"}


def test_the_private_and_async_stdlib_network_surface_is_forbidden() -> None:
    # Red-team (PROVEN): `_socket`/`_ssl` are the C base modules behind socket/ssl and are stdlib,
    # so a denylist of the PUBLIC names alone let raw TCP into application/ with a green gate; the
    # runtime conftest guard falls to the same name (it can only patch the Python subclass). os /
    # asyncio / ctypes / selectors are the same hole for process-spawn and raw connections, and
    # sqlite3 is the driver type AGENTS.md forbids in the core by name (INV-1, R-ARCH-1).
    for banned in (
        "import _socket",
        "import _ssl",
        "import asyncio",
        "import ctypes",
        "import os",
        "import selectors",
        "import sqlite3",
        "import multiprocessing",
        "import urllib",  # bare root: reaches urllib.request at runtime once anything imports it
        "from logging.handlers import HTTPHandler",  # ships log records over the network (R-PII-1)
    ):
        assert forbidden_core_imports(banned) != set(), f"should forbid: {banned!r}"


@pytest.mark.parametrize("path", sorted(_MOD._FORBIDDEN_PATHS))
def test_the_leaf_of_a_two_token_from_import_is_judged_for_every_forbidden_path(path: str) -> None:
    # Mutation audit (UNGUARDED): reverting the generalised `else` branch to
    # `elif node.module == "urllib"` left all 13 tests green, while the mutant returned set() for
    # `from logging import handlers` — HTTPHandler/SocketHandler ship log records over the network
    # (INV-1, R-PII-1). Only the SINGLE-token spelling (`from logging.handlers import HTTPHandler`)
    # was ever tested, and it takes the other branch. Enumerated over every forbidden path, so the
    # next one added is covered on the day it is added, in both spellings.
    root, leaf = path.rsplit(".", 1)
    assert forbidden_core_imports(f"from {root} import {leaf}\n") == {path}
    assert forbidden_core_imports(f"from {path} import something\n") == {path}
    assert forbidden_core_imports(f"from {root} import {leaf} as alias\n") == {path}


@pytest.mark.parametrize("path", sorted(_MOD._FORBIDDEN_PATHS))
def test_binding_the_root_of_any_forbidden_path_is_refused(path: str) -> None:
    # THE class test for C24 on the static axis. The rule "a plain `import X` that binds a root
    # whose submodules are I/O is forbidden" had been written for exactly ONE root: `urllib` was
    # listed, `logging` was not, though both have I/O submodules in _FORBIDDEN_PATHS. The set is
    # now DERIVED from those paths, so declaring a submodule forbidden forbids binding its root —
    # and this test enumerates the derivation, so a hand-written set cannot come back.
    root = path.split(".", maxsplit=1)[0]
    assert root in _MOD._ROOT_IMPORT_FORBIDDEN, f"{root!r} owns {path!r} but is bindable"
    assert forbidden_core_imports(f"import {root}\n") == {root}
    assert forbidden_core_imports(f"import {root} as alias\n") == {root}
    assert forbidden_core_imports(f"import {path}\n") == {path}


def test_the_grandfathered_root_binding_debt_is_exact_and_can_only_fall() -> None:
    # The honest residual: 7 core modules still `import logging`, and migrating them also moves the
    # shape scripts/check_no_cv_in_logs.py derives its logger receivers from — so it is its own
    # reviewed diff, not a side effect of this guard. The count is asserted EXACT, so paying the
    # debt down forces the constant down with it and the allowance cannot rot upward (INV-4).
    counted = sum(
        1
        for path in _MOD._core_files()
        if "logging" in forbidden_core_imports(path.read_text(encoding="utf-8"), str(path))
    )
    assert counted == _MOD._ROOT_BINDING_DEBT["logging"], (
        f"{counted} core modules bind `logging`; gates say {_MOD._ROOT_BINDING_DEBT['logging']}. "
        "Lower it in the commit that migrates a module to `from logging import getLogger`."
    )
    assert _MOD._debt_offenses({"logging": counted}) == []
    assert _MOD._debt_offenses({"logging": counted + 1})  # the next binding is a red gate


def test_an_interpreter_only_stdlib_module_is_not_silently_blessed() -> None:
    # Red-team (PROVEN): the allowlist used to be `sys.stdlib_module_names`, a property of the
    # RUNNING interpreter — so `import compression.zstd` (3.14-only) passed on the founder's box and
    # would fail on CI's 3.12, and `import cgi` (removed in 3.13) did the reverse. The explicit
    # allowlist gives ONE verdict on every interpreter.
    assert foreign_imports("import compression.zstd\n") == {"compression"}
    assert foreign_imports("import cgi\n") == {"cgi"}


def test_main_fails_on_a_core_that_imports_the_network_surface(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # End-to-end: a core file dialing out fails the gate (INV-1), even though socket is stdlib.
    core = tmp_path / "domain"
    core.mkdir()
    (tmp_path / "application").mkdir()
    (core / "leak.py").write_text("import socket\n", encoding="utf-8")
    monkeypatch.setattr(_MOD, "REPO_ROOT", tmp_path)  # so main()'s relative_to() resolves
    monkeypatch.setattr(_MOD, "_PACKAGE", tmp_path)
    monkeypatch.setattr(
        _MOD, "_REQUIRED_CORE_DIRS", (tmp_path / "domain", tmp_path / "application")
    )
    assert _MOD.main() == 1


def test_a_module_at_the_PACKAGE_ROOT_is_scanned_as_core(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Red-team (PROVEN): `src/ghirbal/shared.py` sat outside BOTH locks — this scan (domain +
    # application only) and every import-linter contract — so the domain could import it and it
    # could import httpx. The core is now defined by EXCLUSION (everything but adapters/, bootstrap/
    # and __main__.py), so a new sibling module is governed the day it appears.
    (tmp_path / "domain").mkdir()
    (tmp_path / "application").mkdir()
    (tmp_path / "domain" / "pure.py").write_text("import json\n", encoding="utf-8")
    (tmp_path / "shared.py").write_text("import httpx\n", encoding="utf-8")
    monkeypatch.setattr(_MOD, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(_MOD, "_PACKAGE", tmp_path)
    monkeypatch.setattr(
        _MOD, "_REQUIRED_CORE_DIRS", (tmp_path / "domain", tmp_path / "application")
    )
    # The scope floor is lowered for this two-file fixture ONLY, and only for the assertions that
    # expect a GREEN: without it a 0 would be indistinguishable from a 1, and a 1 would be the
    # floor firing rather than the import being flagged — the "green for the wrong reason" shape
    # the mutation audit found next door in test_check_file_length.py.
    monkeypatch.setattr(_MOD, "SCOPE_FLOOR", 1)
    assert _MOD.main() == 1
    # ...while the entry point, which legitimately wires uvicorn, stays out of the core scan.
    (tmp_path / "shared.py").unlink()
    (tmp_path / "__main__.py").write_text("import uvicorn\n", encoding="utf-8")
    assert _MOD.main() == 0


def test_the_real_core_tree_passes() -> None:
    assert _MOD.main() == 0  # the shipped core (domain + application + package root) is pure


def test_a_shrunken_core_scan_fails_closed_even_when_every_file_is_pure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The other half of C32: scanning ONE pure file out of 36 used to print "core is pure" and exit
    # 0. Purity over a scope nobody checked is not evidence of anything (INV-4).
    for name in ("domain", "application"):
        (tmp_path / name).mkdir()
    (tmp_path / "domain" / "pure.py").write_text("import json\n", encoding="utf-8")
    monkeypatch.setattr(_MOD, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(_MOD, "_PACKAGE", tmp_path)
    monkeypatch.setattr(
        _MOD, "_REQUIRED_CORE_DIRS", (tmp_path / "domain", tmp_path / "application")
    )
    assert _MOD.main() == 1
