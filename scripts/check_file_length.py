"""Fail if any tracked source file exceeds 400 lines (CON-SIZE / R-CODE-5)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

MAX_LINES = 400
EXTS = {".py", ".ts", ".tsx", ".js", ".mjs", ".svelte"}  # .mjs: the project's node test modules
EXCLUDE_DIRS = {".git", ".venv", "node_modules", "dist", "build", ".ruff_cache", ".pytest_cache"}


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


def _tracked_files() -> list[Path]:
    root = _repo_root()
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files"], capture_output=True, text=True, check=True
        ).stdout
        return [root / p for p in out.splitlines() if p]
    except (subprocess.CalledProcessError, FileNotFoundError):
        return [p for p in root.rglob("*") if p.is_file()]


def main() -> int:
    offenders: list[tuple[Path, int]] = []
    for path in _tracked_files():
        if path.suffix not in EXTS or any(part in EXCLUDE_DIRS for part in path.parts):
            continue
        try:
            with path.open("r", encoding="utf-8", errors="ignore") as handle:
                count = sum(1 for _ in handle)
        except OSError:
            continue
        if count > MAX_LINES:
            offenders.append((path, count))

    for path, count in offenders:
        print(f"{path}: {count} lines (> {MAX_LINES})")
    if offenders:
        print(f"\n{len(offenders)} file(s) exceed {MAX_LINES} lines.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
