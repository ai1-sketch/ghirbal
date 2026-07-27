"""Fail if the core imports anything outside the pure-computation stdlib + ``ghirbal``.

The core is framework-free: no FastAPI, SQLite, httpx, PyMuPDF, onnxruntime, or any other adapter
dependency (R-ARCH-1, INV-1). import-linter's "Domain is pure" contract only *blocklists* named
packages, so a new dependency (``import httpx`` in the core) sails through CI; this guard inverts
that to an ALLOWLIST so the lock holds as the dependency set grows. The guard needs no dependency.

The allowlist is the STDLIB SUBSET the core may use, written out explicitly (``_ALLOWED_STDLIB``)
rather than derived from ``sys.stdlib_module_names``:
- a denylist of I/O modules is unwinnable — ``_socket``/``_ssl`` are stdlib too, and a red-team
  proved raw TCP from ``application/`` passed every gate through them (INV-1);
- ``sys.stdlib_module_names`` is a property of the RUNNING interpreter, so the same core tree got
  opposite verdicts on 3.12 (CI) and 3.14 (the local gate). An explicit set is deterministic.
Adding a name to ``_ALLOWED_STDLIB`` is a deliberate design decision, which is the point: a core
module that needs ``os``/``asyncio``/``sqlite3`` is asking to be an adapter instead.

Scope, stated honestly:
- This is the DEPENDENCY-SET axis. The layer DIRECTION (application must not import adapters, even
  though ``ghirbal.adapters`` is allowed here) is a separate lock — import-linter's "layers"
  contract. Neither alone is sufficient; deleting either re-opens a hole.
- STATIC only: ``importlib.import_module("httpx")``, ``__import__``, and ``exec``-string imports are
  invisible to an AST scan (they read as a review red flag instead).
- The CORE is every ``.py`` under ``src/ghirbal`` EXCEPT ``adapters/``, ``bootstrap/`` and
  ``__main__.py`` — defined by exclusion so a NEW sibling package (a ``shared/``, ``services/``) is
  scanned by default. A red-team laundered httpx into the domain through exactly such a module,
  which the old ``domain``+``application``-only scan never read.
- ``pathlib`` and ``importlib.resources`` ARE allowed (the core reads its own prompt assets), so
  "no I/O in the core" is not absolute — file reads are; network and process spawning are not.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # scripts/ is not a package (see _gate)

from _gate import report  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
_PACKAGE = REPO_ROOT / "src" / "ghirbal"
# The layers that own I/O (adapters, bootstrap) plus the entry point — everything else is core.
_NON_CORE_DIRS = frozenset({"adapters", "bootstrap"})
_NON_CORE_FILES = frozenset({"__main__.py"})
# Named so a rename/move of either cannot be swallowed as "nothing to scan" (see main()).
_REQUIRED_CORE_DIRS = (_PACKAGE / "domain", _PACKAGE / "application")

# ``_typeshed`` is a typing-only stub root (not a runtime module, absent from stdlib names) that
# legitimately appears under ``if TYPE_CHECKING:``; allow it so it isn't a false positive.
_ALLOWED_NON_STDLIB = frozenset({"ghirbal", "_typeshed"})
# The pure-computation stdlib. Deliberately EXCLUDED (each is an adapter's job, not the core's):
# os / sys / io / shutil / tempfile / subprocess / multiprocessing / signal / ctypes / mmap /
# socket / _socket / ssl / _ssl / asyncio / selectors / select / http / urllib.request / sqlite3 /
# pickle / xml / wsgiref / webbrowser / logging.handlers.
_ALLOWED_STDLIB = frozenset(
    {
        "__future__",
        "abc",
        "array",
        "base64",
        "binascii",
        "bisect",
        "calendar",
        "cmath",
        "collections",
        "contextlib",
        "contextvars",
        "copy",
        "dataclasses",
        "datetime",
        "decimal",
        "difflib",
        "enum",
        "fnmatch",
        "fractions",
        "functools",
        "graphlib",
        "hashlib",
        "heapq",
        "hmac",
        "importlib",  # importlib.resources — the core reads its own packaged prompt assets
        "itertools",
        "json",
        "keyword",
        "logging",  # logging.handlers is denied below: it ships log records over the network
        "math",
        "numbers",
        "operator",
        "pathlib",
        "queue",
        "random",
        "re",
        "secrets",
        "statistics",
        "string",
        "struct",
        "textwrap",
        "threading",
        "time",
        "types",
        "typing",
        "unicodedata",
        "urllib",  # only the urllib.parse LEAF — urllib.request/error are denied below
        "uuid",
        "warnings",
        "weakref",
        "zoneinfo",
    }
)
_ALLOWED = _ALLOWED_STDLIB | _ALLOWED_NON_STDLIB

# Names that are NOT in the allowlist but earn a sharper INV-1 message than "not on the allowlist":
# these are the network/process surface the core must never reach for, so the failure names the
# invariant instead of the list. (Anything absent from BOTH sets still fails — allowlist wins.)
_FORBIDDEN_ROOTS = frozenset(
    {
        "socket",
        "_socket",  # the C base class: patching socket.socket does NOT cover it (red-team, INV-1)
        "ssl",
        "_ssl",
        "socketserver",
        "http",
        "ftplib",
        "smtplib",
        "poplib",
        "imaplib",
        "nntplib",
        "telnetlib",
        "xmlrpc",
        "webbrowser",
        "wsgiref",
        "asyncio",  # asyncio.open_connection is a raw TCP client
        "selectors",
        "select",
        "subprocess",
        "multiprocessing",
        "os",  # os.system / os.popen / os.spawn* — the most direct process-spawn in the stdlib
        "nt",
        "posix",
        "ctypes",  # ctypes.CDLL reaches any native symbol, including the socket API
        "sqlite3",  # "No FastAPI / SQLite / parser / llama.cpp types ever enter the core"
    }
)
# Submodules of an ALLOWED root that are themselves I/O — the allowlist cannot see them.
_FORBIDDEN_PATHS = frozenset(
    {"urllib.request", "urllib.error", "logging.handlers", "logging.config"}
)
# Roots that must never end up BOUND in a core module's namespace: the name reaches
# ``urllib.request.urlopen`` at runtime the moment anything else in the process imports that
# submodule (httpx always does). ``import a.b`` binds ``a``, not ``a.b`` — MEASURED across two
# modules: `import urllib`, `import urllib.parse` and `import urllib as u` all reach urlopen, while
# `import urllib.parse as up`, `from urllib import parse` and `from urllib.parse import quote` bind
# only the leaf and cannot. So the allowed forms are the ``from``-imports (or a dotted alias) —
# never a plain ``import urllib[.parse]`` (see _binds_forbidden_root).
#
# DERIVED from _FORBIDDEN_PATHS, never hand-listed: declaring a submodule forbidden now forbids
# binding its root automatically. Hand-listing was the bug — the rule was written for exactly one
# root while ``logging.handlers``/``logging.config`` sat in _FORBIDDEN_PATHS and plain
# ``import logging`` stayed legal. MEASURED: after `import logging` alone `logging.handlers` is
# absent, but once ANY module in the process imports uvicorn it appears, and
# ``logging.handlers.HTTPHandler``/``SocketHandler`` ship log records over the network (INV-1,
# R-PII-1). Same class, same fix, one token wide.
_ROOT_IMPORT_FORBIDDEN = frozenset(path.split(".")[0] for path in _FORBIDDEN_PATHS)

# The one root carrying EXISTING debt, ratcheted rather than grandfathered. `from logging import
# getLogger` binds the LEAF and cannot reach `.handlers`; until the core modules are migrated the
# count may only FALL, and the next binding is a red gate. The migration is deliberately NOT done
# in the same change as this guard: it also moves the shape that
# scripts/check_no_cv_in_logs.py derives its logger receivers from, so it is its own reviewed diff.
# tests/unit/test_check_core_purity.py asserts the count is EXACT, so paying the debt down forces
# the number down with it and the allowance cannot rot upward.
_ROOT_BINDING_DEBT: dict[str, int] = {"logging": 7}
SCOPE_FLOOR = 30  # measured 36 core .py 2026-07-26 — a collapsed scope must be loud (INV-4)


def _import_roots(tree: ast.Module) -> set[str]:
    """The top-level package of every ABSOLUTE import in a module (relative imports are ghirbal)."""
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def foreign_imports(source: str, filename: str = "<core>") -> set[str]:
    """The import ROOTS in ``source`` that are not on the core's allowlist (the offenders)."""
    return _import_roots(ast.parse(source, filename=filename)) - _ALLOWED


def _module_is_forbidden(module: str) -> bool:
    if module.split(".", 1)[0] in _FORBIDDEN_ROOTS:
        return True
    return any(module == path or module.startswith(f"{path}.") for path in _FORBIDDEN_PATHS)


def _binds_forbidden_root(alias: ast.alias) -> bool:
    """``import X[.Y]`` that leaves the forbidden ROOT ``X`` bound in the importing namespace.

    Judging ``alias.name`` whole matched only the bare ``import urllib`` and let the MORE idiomatic
    ``import urllib.parse`` through — same class, one token, and it binds ``urllib`` just as fully
    (red-team). The one plain form that does NOT bind the root is the dotted alias
    (``import urllib.parse as up``), which binds the leaf only; the ``from``-imports never reach
    this branch at all.
    """
    if alias.name.split(".")[0] not in _ROOT_IMPORT_FORBIDDEN:
        return False
    return not ("." in alias.name and alias.asname is not None)


def forbidden_core_imports(source: str, filename: str = "<core>") -> set[str]:
    """Network/process/persistence stdlib modules imported statically by ``source``."""
    offenders: set[str] = set()
    for node in ast.walk(ast.parse(source, filename=filename)):
        if isinstance(node, ast.Import):
            offenders.update(
                alias.name
                for alias in node.names
                if _module_is_forbidden(alias.name) or _binds_forbidden_root(alias)
            )
            continue
        if not (isinstance(node, ast.ImportFrom) and node.level == 0 and node.module):
            continue
        if _module_is_forbidden(node.module):
            offenders.add(node.module)
        else:  # ``from urllib import request`` / ``from logging import handlers`` — judge the leaf
            offenders.update(
                module
                for alias in node.names
                if _module_is_forbidden(module := f"{node.module}.{alias.name}")
            )
    return offenders


def _core_files() -> list[Path]:
    """Every ``.py`` under ``src/ghirbal`` that is core: not an adapter, bootstrap, or the entry."""
    files: list[Path] = []
    for path in sorted(_PACKAGE.rglob("*.py")):
        rel = path.relative_to(_PACKAGE)
        if rel.parts[0] in _NON_CORE_DIRS or rel.as_posix() in _NON_CORE_FILES:
            continue
        files.append(path)
    return files


def _missing_core_dirs() -> list[Path]:
    return [d for d in _REQUIRED_CORE_DIRS if not d.is_dir()]


def _debt_offenses(found: dict[str, int]) -> list[str]:
    """The ratchet on the grandfathered root bindings: the count may fall, never rise."""
    offenses: list[str] = []
    for root, allowed in _ROOT_BINDING_DEBT.items():
        count = found.get(root, 0)
        print(f"root-binding debt: {count}/{allowed} core modules still bind {root!r}")
        if count > allowed:
            offenses.append(
                f"{count} core modules bind the root {root!r} but only {allowed} are grandfathered "
                f"— write `from {root} import <leaf>`, which cannot reach its I/O submodules "
                "(R-ARCH-1, INV-1)"
            )
    return offenses


def _scan_core() -> tuple[list[str], list[str], int]:
    """(allowlist offenders, forbidden-I/O offenders, files scanned) over every core module."""
    offenders: list[str] = []
    forbidden_offenders: list[str] = []
    debt: dict[str, int] = {}
    scanned = 0
    for path in _core_files():
        scanned += 1
        rel = path.relative_to(REPO_ROOT).as_posix()
        source = path.read_text(encoding="utf-8")
        offenders.extend(
            f"{rel} imports {root!r}" for root in sorted(foreign_imports(source, str(path)))
        )
        for module in sorted(forbidden_core_imports(source, str(path))):
            if module in _ROOT_BINDING_DEBT:
                debt[module] = debt.get(module, 0) + 1
                continue
            forbidden_offenders.append(
                f"{rel} imports the network/process surface {module!r} — "
                "I/O belongs in an adapter (R-ARCH-1, INV-1)"
            )
    forbidden_offenders.extend(_debt_offenses(debt))
    return offenders, forbidden_offenders, scanned


def main() -> int:
    print(f"scanning core purity: {_PACKAGE} minus {', '.join(sorted(_NON_CORE_DIRS))}/")
    # Fail CLOSED on a PARTIAL scan too, never a silent green: renaming domain/ left the guard
    # scanning application/ alone while still printing "core is pure" (red-team). A guard that
    # verified half of what it names re-creates the toothless contract it exists to kill (INV-4).
    if missing := _missing_core_dirs():
        for path in missing:
            print(f"core dir not found: {path} — did it move? (refusing a partial scan)")
        return 1

    offenders, forbidden_offenders, scanned = _scan_core()

    if scanned == 0:
        print(f"no core .py found under {_PACKAGE} — did the package move?")
        return 1
    if offenders:
        print("R-ARCH-1 VIOLATION — the core may import only the allowlisted stdlib + ghirbal:")
        for offender in offenders:
            print(f"  {offender}")
    if forbidden_offenders:
        print("R-ARCH-1 / INV-1 VIOLATION — forbidden I/O surface imported by the core:")
        for offender in forbidden_offenders:
            print(f"  {offender}")
    if offenders or forbidden_offenders:
        return 1
    return report(scanned, SCOPE_FLOOR, "core files importing only allowlisted stdlib+ghirbal")


if __name__ == "__main__":
    sys.exit(main())
