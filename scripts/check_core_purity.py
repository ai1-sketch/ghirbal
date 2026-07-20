"""Fail if ``domain`` or ``application`` imports anything but stdlib + ghirbal (R-ARCH-1).

The core is framework-free: no FastAPI, SQLite, httpx, PyMuPDF, onnxruntime, or any other adapter
dependency. import-linter's "Domain is pure" contract only *blocklists* four named packages, so a
new dependency (``import httpx`` in the core) sails through CI; this guard inverts that to an
ALLOWLIST — only the standard library and ``ghirbal`` are permitted — so the lock holds as the
dependency set grows. Stdlib only (``ast`` + ``sys.stdlib_module_names``), so it needs no install.

Scope, stated honestly:
- This is the DEPENDENCY-SET axis. The layer DIRECTION (application must not import adapters, even
  though ``ghirbal.adapters`` is allowed here) is a separate lock — import-linter's "layers"
  contract. Neither alone is sufficient; deleting either re-opens a hole.
- STATIC only: ``importlib.import_module("httpx")``, ``__import__``, and ``exec``-string imports are
  invisible to an AST scan (they read as a review red flag instead).
- "stdlib" includes the network/subprocess surface (``socket``, ``urllib``, ``subprocess``, …); the
  no-network promise (INV-1) is enforced separately by the socket guard in ``tests/conftest.py``.
- Only ``domain`` + ``application`` are scanned. A module placed directly at ``src/ghirbal/*.py``
  would be outside both this scan and the layer contract — keep shared logic inside the layers.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
_CORE_DIRS = (
    REPO_ROOT / "src" / "ghirbal" / "domain",
    REPO_ROOT / "src" / "ghirbal" / "application",
)
# ``_typeshed`` is a typing-only stub root (not a runtime module, absent from stdlib names)
# that legitimately appears under ``if TYPE_CHECKING:``; allow it so it isn't a false positive.
_ALLOWED = set(sys.stdlib_module_names) | {"ghirbal", "_typeshed"}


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
    """The import roots in ``source`` that are neither stdlib nor ``ghirbal`` (the offenders)."""
    return _import_roots(ast.parse(source, filename=filename)) - _ALLOWED


def main() -> int:
    print(f"scanning core purity: {', '.join(d.name for d in _CORE_DIRS)}")
    offenders: list[str] = []
    scanned = 0
    for core_dir in _CORE_DIRS:
        if not core_dir.exists():
            continue
        for path in sorted(core_dir.rglob("*.py")):
            scanned += 1
            rel = path.relative_to(REPO_ROOT).as_posix()
            offenders.extend(
                f"{rel} imports {root!r}"
                for root in sorted(foreign_imports(path.read_text(encoding="utf-8"), str(path)))
            )

    if scanned == 0:
        # Fail CLOSED, never a silent green: a guard that scanned nothing (the core dirs moved or a
        # rename broke the paths) would re-create the toothless contract it exists to kill (INV-4).
        print(f"core dirs not found under {REPO_ROOT} — did domain/ or application/ move?")
        return 1
    if offenders:
        print("R-ARCH-1 VIOLATION — the core may import only stdlib + ghirbal:")
        for offender in offenders:
            print(f"  {offender}")
        return 1
    print(f"core is pure: {scanned} files import only stdlib + ghirbal")
    return 0


if __name__ == "__main__":
    sys.exit(main())
