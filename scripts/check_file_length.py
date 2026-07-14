"""Fail if any tracked source file exceeds 400 lines (CON-SIZE / R-CODE-5)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

MAX_LINES = 400
EXTS = {".py", ".ts", ".tsx", ".js", ".svelte"}
EXCLUDE_DIRS = {".git", ".venv", "node_modules", "dist", "build", ".ruff_cache", ".pytest_cache"}


def _tracked_files() -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files"], capture_output=True, text=True, check=True).stdout
        return [Path(p) for p in out.splitlines() if p]
    except (subprocess.CalledProcessError, FileNotFoundError):
        return [p for p in Path(".").rglob("*") if p.is_file()]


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
