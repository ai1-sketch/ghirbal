"""The BUILT artifacts must carry exactly what we mean them to (R-PKG-1/2, R-PII-1).

Nothing tested the packaged output before, and the config that decides it was a deny-list borrowed
from `.gitignore` — a file written for version control, not for distribution. Two measured
red-team results:

* the sdist was an unscoped snapshot of the working tree — 523 members, 257 of them `.hypothesis/`
  files and 177 embedding the maintainer's absolute home path — and that tarball is precisely the
  "corresponding source" AGPL forces us to publish. Any CV export a test left behind would have
  shipped with it.
* the wheel silently DROPPED files `.gitignore` happened to match, so a future
  `src/ghirbal/domain/models/` package would have been missing from the release with no warning.

`uv build --offline` is deterministic here: CI's `uv sync --locked` step has already put the pinned
build backend in the cache, so this makes no network call (INV-1).
"""

from __future__ import annotations

import ast
import importlib.metadata
import re
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_FORBIDDEN = re.compile(r"__pycache__|\.hypothesis|\.env|\.pyc$|\.db|\.gguf|\.onnx|test-tmp")


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> tuple[list[str], list[str]]:
    """(sdist members, wheel members) — built once for the module; a failed build fails the test."""
    out = tmp_path_factory.mktemp("dist")
    result = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["uv", "build", "--offline", "--out-dir", str(out)],  # noqa: S607 — uv is on the gate's PATH
        cwd=_REPO,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,  # the assert below reports the build's own stderr, not a CalledProcessError
    )
    assert result.returncode == 0, f"uv build failed: {result.stderr[-2000:]}"
    sdist = next(out.glob("*.tar.gz"))
    wheel = next(out.glob("*.whl"))
    with tarfile.open(sdist) as archive:
        sdist_members = archive.getnames()
    return sdist_members, zipfile.ZipFile(wheel).namelist()


def test_the_sdist_carries_the_corresponding_source_and_nothing_else(
    built: tuple[list[str], list[str]],
) -> None:
    sdist, _ = built
    for required in ("src/ghirbal/__main__.py", "pyproject.toml", "uv.lock", "LICENSE"):
        assert any(m.endswith(required) for m in sdist), f"AGPL source is missing {required}"
    strays = [m for m in sdist if _FORBIDDEN.search(m)]
    assert strays == [], f"the sdist leaks developer-tree files: {strays[:10]}"
    # The allow-list must stay ANCHORED: unanchored "README.md"/".gitignore" patterns re-admitted
    # `team/memory/README.md` and `.hypothesis/.gitignore` into a tarball meant to exclude them.
    top_level = {m.split("/")[1] for m in sdist if m.count("/") >= 1}
    assert "team" not in top_level and ".hypothesis" not in top_level


def test_the_wheel_carries_the_ui_and_the_prompts(built: tuple[list[str], list[str]]) -> None:
    # A mass file relocation (the app.py -> routes/ split, the cv.py -> untrusted_text.py split) is
    # exactly the change that drops a data directory, and the full gate would stay green because
    # `uv sync` installs the project EDITABLE, reading straight from src/.
    _, wheel = built
    assert any("/static/" in m for m in wheel), "the wheel ships no UI bundle"
    assert any("/resources/prompts/" in m for m in wheel), "the wheel ships no model prompts"
    assert any(m.endswith("dist-info/entry_points.txt") for m in wheel), "no `ghirbal` entry point"
    strays = [m for m in wheel if _FORBIDDEN.search(m)]
    assert strays == [], f"the wheel leaks non-source files: {strays[:10]}"


def _third_party_import_roots() -> set[str]:
    """Every non-stdlib, non-ghirbal package `src/` imports by name (static, absolute imports)."""
    roots: set[str] = set()
    for path in (_REPO / "src" / "ghirbal").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                roots.add(node.module.split(".")[0])
    return {r for r in roots if r not in sys.stdlib_module_names} - {"ghirbal", "_typeshed"}


def test_every_package_src_imports_is_a_declared_dependency() -> None:
    # `starlette` was imported DIRECTLY by app.py (TrustedHostMiddleware — the Host-header defense,
    # R-SEC-1) and body_limit.py, but named nowhere in [project.dependencies]: the shipped wheel's
    # metadata omitted it and fastapi's own unbounded floor was the only thing installing it. An
    # install resolving fastapi to a build that dropped/renamed starlette gets an ImportError at
    # start — from a metadata gap, not a code change. Import name -> distribution comes from the
    # installed env (`docx` is `python-docx`), so the check is exact rather than a name guess.
    declared = {
        re.split(r"[<>=!~\[ ]", spec, maxsplit=1)[0].replace("_", "-").lower()
        for spec in tomllib.loads((_REPO / "pyproject.toml").read_text(encoding="utf-8"))[
            "project"
        ]["dependencies"]
    }
    provided_by = importlib.metadata.packages_distributions()
    undeclared = sorted(
        root
        for root in _third_party_import_roots()
        if not any(dist.replace("_", "-").lower() in declared for dist in provided_by.get(root, ()))
    )
    assert undeclared == [], (
        f"src/ imports {undeclared} but [project.dependencies] does not declare it — "
        "the wheel would ship metadata that omits a package the code needs (R-PKG-1)"
    )
