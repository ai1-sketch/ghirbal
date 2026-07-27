"""pyproject.toml's supply-chain and architecture locks must be readable by a machine (R-PKG-1).

Every assertion here guards a fix that the mutation audit deleted with the whole suite still green:
- ``requires = ["hatchling==1.31.0"]`` — uv.lock provably cannot cover build-system requires, so an
  unpinned backend is arbitrary Python fetched and EXECUTED before ruff, pyright or pytest run.
  Unpinning it left tests/unit/test_packaging.py fully green (`grep -rn hatchling tests/` found
  nothing at all).
- ``[tool.hatch.build] ignore-vcs = true`` — the wheel manifest must be declared, not inherited from
  .gitignore. Deleting it stayed green only because no currently-ignored path happens to sit inside
  today's payload: the silent-drop failure mode is exactly what the setting exists to prevent.
- ``[tool.ruff.format] line-ending = "lf"`` — deleting it left `ruff format --check .` reporting
  "171 files already formatted", because the one-time CRLF sweep had landed; the check can only
  fail on FUTURE drift and nothing asserted the setting itself.
- the three import-linter contracts — deleting two of them left `lint-imports` printing
  "Contracts: 3 kept, 0 broken" and exiting 0. A gate that silently drops from five locks to three
  and still says PASS is the C32 shape one directory over.

They are asserted by NAME and by SHAPE rather than by count: a count-only test closes the
delete-a-lock hole but says nothing about which lock was deleted.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_PYPROJECT = _ROOT / "pyproject.toml"
_CI_TEXT = (_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
_CONFIG: dict[str, Any] = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
_TOOL: dict[str, Any] = _CONFIG["tool"]

# Every architecture lock that ships today, by name. Deleting one must fail HERE, because
# lint-imports reports a clean pass over whatever contracts remain.
_REQUIRED_CONTRACTS = frozenset(
    {
        "Domain is pure (no framework/adapter/app imports)",
        "The core (domain + application) never imports a driver or a framework (R-ARCH-1)",
        "Hexagonal layers (higher may import lower, never the reverse)",
        "Adapters: inbound and outbound never import each other (R-ARCH-6)",
        "Only bootstrap may import a concrete outbound adapter (R-ARCH-3)",
    }
)


def _contracts() -> list[dict[str, Any]]:
    return _TOOL["importlinter"]["contracts"]


@pytest.mark.parametrize("name", sorted(_REQUIRED_CONTRACTS))
def test_every_shipped_architecture_contract_is_still_declared(name: str) -> None:
    assert name in {contract["name"] for contract in _contracts()}, (
        f"import-linter contract {name!r} was deleted. `lint-imports` reports "
        "'Contracts: N kept, 0 broken' over whatever survives, so removing a lock is invisible "
        "to the gate that is supposed to enforce it (R-ARCH-1)."
    )


def test_the_layers_contract_is_exhaustive() -> None:
    # Without `exhaustive`, a brand-new sibling package (ghirbal/shared/, ghirbal/services/) belongs
    # to no layer, so nothing constrains it and it may import httpx, sockets and adapters freely
    # while all contracts stay green (red-team). `exhaustive` is what makes it a LOCK, not a list.
    layers = [c for c in _contracts() if c["type"] == "layers"]
    assert layers and all(c.get("exhaustive") is True for c in layers)


def test_the_build_backend_is_pinned_exactly() -> None:
    # uv.lock cannot cover build-system requires — an unbounded `requires = ["hatchling"]` means
    # every cold-cache `uv sync`/`uv build` resolves and EXECUTES a freshly fetched build backend:
    # arbitrary Python with repo write access, running before any gate, outside the lock (R-PKG-1).
    requires = _CONFIG["build-system"]["requires"]
    assert requires, "[build-system].requires is empty — the backend is whatever pip resolves"
    unpinned = [spec for spec in requires if "==" not in spec]
    assert not unpinned, f"build backend(s) not pinned to an exact version: {unpinned}"


def test_the_wheel_manifest_is_declared_not_inherited_from_gitignore() -> None:
    # hatchling's default selection honours VCS ignore files, so .gitignore's `models/` and `*.db`
    # would silently DELETE a future src/ghirbal/**/models/ package or .db fixture from the shipped
    # wheel with no warning. A build manifest must not be a side effect of a VCS file.
    assert _TOOL["hatch"]["build"]["ignore-vcs"] is True


def test_the_formatter_pins_lf_line_endings() -> None:
    # .gitattributes mandates LF, but git normalises on READ: ten tracked files carried CRLF in the
    # worktree with `git status` clean, and the same commit then built two wheels with different
    # sha256s — R-PKG-1's reproducible-build claim, falsified. `ruff format --check` cannot fail on
    # this today (the sweep already landed), so the SETTING is what has to be asserted.
    assert _TOOL["ruff"]["format"]["line-ending"] == "lf"


def test_no_tracked_file_carries_a_crlf_line_ending_in_the_index() -> None:
    # The other half, which ruff cannot see: docs, JSON and YAML are outside its reach and they all
    # ship in the sdist. The assertion is on the INDEX (`i/crlf`), not the worktree, because that is
    # the invariant the repo actually claims: a release is built from a clean checkout, git writes
    # LF on checkout, and the `mixed-line-ending --fix=lf` hook normalises on the way INTO the
    # index. pyproject names worktree-only drift as the known residual — an editor rewriting a doc
    # as CRLF without committing it. Asserting `w/crlf` here would contradict that documented
    # boundary and red on every editor that has not saved yet; `i/crlf` is what breaks a build.
    import subprocess  # noqa: PLC0415 — a gate test that shells out to git, like scripts/ does

    out = subprocess.run(
        ["git", "ls-files", "--eol"],  # noqa: S603, S607 — same `git` the gate scripts shell out to
        capture_output=True,
        text=True,
        check=True,
        cwd=_ROOT,
    ).stdout
    crlf = [line for line in out.splitlines() if "i/crlf" in line]
    assert not crlf, f"{len(crlf)} tracked file(s) carry CRLF in the index: {crlf[:5]}"


def test_every_declaration_of_the_target_interpreter_agrees() -> None:
    # An external input addressed by a mutable name (C19): ruff, pyright, CI and the packaging
    # floor each name the interpreter separately, and nothing reconciled them. They must agree, or
    # the code is type-checked for one version and executed on another.
    ci_python = re.search(r'python-version:\s*"([\d.]+)"', _CI_TEXT)
    assert ci_python is not None, "ci.yml no longer pins the interpreter"
    declared = {
        "ruff target-version": _TOOL["ruff"]["target-version"].removeprefix("py"),
        "pyright pythonVersion": _TOOL["pyright"]["pythonVersion"].replace(".", ""),
        "ci.yml python-version": ci_python.group(1).replace(".", ""),
        "requires-python floor": _CONFIG["project"]["requires-python"]
        .lstrip(">=")
        .replace(".", ""),
    }
    assert len(set(declared.values())) == 1, f"interpreter declarations disagree: {declared}"


def test_the_coverage_gate_names_a_source_and_a_floor() -> None:
    # The gate can be switched off by emptying `source` (nothing measured -> trivially 100%).
    assert _TOOL["coverage"]["run"]["source"], "[tool.coverage.run] source is empty"
    assert _TOOL["coverage"]["report"]["fail_under"] >= 90  # R-TEST-4 [P1]
