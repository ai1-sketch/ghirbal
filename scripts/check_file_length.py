"""Fail if any tracked source file exceeds 400 lines (CON-SIZE / R-CODE-5)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

MAX_LINES = 400
# R-CODE-5 caps a FILE, with no extension carve-out. The client is a deliberately no-build
# vanilla-JS app whose natural growth path is HTML and CSS (index.html already carries an inline
# <script>), so those count too — a red-team grew app.html to 502 lines past a green gate.
EXTS = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",  # the project's node test modules
    ".cjs",
    ".mts",
    ".cts",
    ".svelte",
    ".vue",
    ".html",
    ".css",
}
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


def main() -> int:
    offenders: list[tuple[Path, int]] = []
    tracked_files = _tracked_files()
    if not tracked_files:
        print("no tracked files found — git and filesystem fallback produced nothing")
        return 1
    scanned = 0
    for path, relpath in tracked_files:
        if path.suffix not in EXTS or any(part in EXCLUDE_DIRS for part in relpath.parts):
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
    if scanned == 0:
        # Fail CLOSED like its three sibling guards: tracked files existed but NONE had a scannable
        # extension (a src/ move, an EXTS regression), so the guard verified nothing and printed
        # nothing — a green on an empty scan is the failure mode this file was twice hardened
        # against (INV-4, red-team).
        print(f"no file with a {'/'.join(sorted(EXTS))} extension was scanned — did src/ move?")
        return 1
    print(f"{scanned} source files within the {MAX_LINES}-line cap")
    return 0


if __name__ == "__main__":
    sys.exit(main())
