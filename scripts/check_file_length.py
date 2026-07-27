"""Fail if any tracked file exceeds 400 lines (CON-SIZE / R-CODE-5). Deny-by-default scope."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # scripts/ is not a package (see _gate)

from _gate import report  # noqa: E402

MAX_LINES = 400
# R-CODE-5 caps a FILE with no extension carve-out, so the SCOPE is deny-by-default: every tracked
# file is capped unless its extension carries a written reason below. The old inclusion list was
# itself the bug — MEASURED at 500 lines and silently green: `.pyi`, `.htm`, `.scss`, `.xhtml`,
# `.ps1`, `.sh`, `.md`. `.htm` and `.scss` are the ALTERNATE SPELLINGS of the two extensions the
# previous fix had just added, and `.ps1`/`.sh` are executable logic sitting in this very directory.
# An inclusion list re-opens on every new file type someone introduces and nothing says so; an
# exemption list re-opens only through a reviewed diff that has to write down why (C18).
EXEMPT_EXTS: dict[str, str] = {
    ".lock": "resolver output — its length is the dependency graph's, not a human's",
    ".json": "structured data (fixtures, corpora, tool manifests) — length tracks the dataset",
}
EXCLUDE_DIRS = {".git", ".venv", "node_modules", "dist", "build", ".ruff_cache", ".pytest_cache"}
_BINARY_PROBE = 8192  # bytes read to decide "this file has bytes, not lines"
# Measured 2026-07-26: 276 tracked files are capped. The floor catches a SCOPE collapse (a `git
# ls-files` run from the wrong cwd, a src/ move) without making an ordinary deletion a chore.
SCOPE_FLOOR = 250


def _repo_root() -> Path:
    # Anchor at the repo ROOT, not the CWD: `git ls-files` from a subdirectory lists only that
    # subtree, so running the guard from scripts/ would silently skip every file under src/ and pass
    # green — a fail-OPEN guard (red-team). --show-toplevel returns an absolute path.
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True
        ).stdout.strip()
        return Path(out) if out else Path(".")
    except (subprocess.CalledProcessError, FileNotFoundError):
        return Path(".")


def _tracked_files() -> list[tuple[Path, Path]]:
    # (absolute path to open, repo-RELATIVE path for the EXCLUDE_DIRS test). The exclusion MUST use
    # the relative path: an absolute one carries the checkout's ancestor dirs, so a repo under a
    # dir named e.g. `build`/`dist`/`.venv` would match on every file and skip them all -- the
    # fail-OPEN the absolute-path switch reopened (red-team). `git ls-files` returns repo-relative.
    root = _repo_root()
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files"], capture_output=True, text=True, check=True
        ).stdout
        return [(root / p, Path(p)) for p in out.splitlines() if p]
    except (subprocess.CalledProcessError, FileNotFoundError):
        return [
            (p, p.relative_to(root) if p.is_absolute() else p)
            for p in root.rglob("*")
            if p.is_file()
        ]


def _is_binary(path: Path) -> bool:
    """A NUL byte in the first block: this file has BYTES, not lines — a cap would be meaningless.

    Decided by CONTENT, never by a list of binary extensions: such a list is the same
    hand-maintained inclusion list this guard exists to stop using, and it would have to grow for
    every new image/model/archive format (C18).
    """
    try:
        with path.open("rb") as handle:
            return b"\x00" in handle.read(_BINARY_PROBE)
    except OSError:
        return False  # unreadable — the line count below fails the same way and skips it


def _is_exempt(path: Path, relpath: Path) -> bool:
    return path.suffix in EXEMPT_EXTS or any(part in EXCLUDE_DIRS for part in relpath.parts)


def main() -> int:
    offenders: list[tuple[Path, int]] = []
    tracked_files = _tracked_files()
    if not tracked_files:
        print("no tracked files found — git and filesystem fallback produced nothing")
        return 1
    scanned = 0
    for path, relpath in tracked_files:
        if _is_exempt(path, relpath) or _is_binary(path):
            continue
        try:
            with path.open("r", encoding="utf-8", errors="ignore") as handle:
                count = sum(1 for _ in handle)
        except OSError:
            continue
        scanned += 1
        if count > MAX_LINES:
            offenders.append((path, count))

    for path, count in offenders:
        print(f"{path}: {count} lines (> {MAX_LINES})")
    if offenders:
        print(f"\n{len(offenders)} file(s) exceed {MAX_LINES} lines.")
        return 1
    # Fail CLOSED on a shrunken scope, not only an empty one: tracked files existed but the guard
    # line-counted far fewer than the committed floor (a src/ move, a new EXEMPT_EXTS row that ate
    # a whole language). A green over a scope nobody checked is the failure this file was hardened
    # against twice (INV-4).
    return report(scanned, SCOPE_FLOOR, "tracked files within the 400-line cap")


if __name__ == "__main__":
    sys.exit(main())
