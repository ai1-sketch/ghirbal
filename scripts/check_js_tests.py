"""Fail if the front-end test glob matches nothing (ADR-0018, INV-4).

``node --test "tests/js/**/*.test.mjs"`` prints ``tests 0 / pass 0`` and exits **0** when the glob
matches nothing — a rename of ``tests/js/``, a ``.spec.mjs`` convention change, or a hook invoked
from the wrong cwd silently switches off the ONLY coverage the 22 vanilla-JS client modules have,
and the green is indistinguishable from a real run (red-team, measured on node v24). Every Python
guard in this repo fails closed on a zero scan; this restores that standard for the JS tier.

Run immediately BEFORE the `node --test` step, in CI and in the pre-push hook. It asserts
DISCOVERY, not execution: if node's own glob implementation ever disagrees with this one, the count
printed here and node's ``tests N`` line are the two numbers to compare.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
JS_TESTS_DIR = REPO_ROOT / "tests" / "js"
PATTERN = "**/*.test.mjs"  # must stay identical to the glob in ci.yml + .pre-commit-config.yaml


def discovered() -> list[Path]:
    if not JS_TESTS_DIR.is_dir():
        return []
    return sorted(JS_TESTS_DIR.glob(PATTERN))


def main() -> int:
    files = discovered()
    if not files:
        print(f"no JS test files matched {JS_TESTS_DIR / PATTERN} — the gate would scan nothing")
        return 1
    print(f"js tests discovered: {len(files)} file(s) under {JS_TESTS_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
