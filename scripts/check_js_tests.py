"""Fail if the front-end test suite shrinks below its committed floor (ADR-0018, INV-4).

``node --test "tests/js/**/*.test.mjs"`` prints ``tests 0 / pass 0`` and exits **0** when the glob
matches nothing — a rename of ``tests/js/``, a ``.spec.mjs`` convention change, or a hook invoked
from the wrong cwd silently switches off the ONLY coverage the 22 vanilla-JS client modules have,
and the green is indistinguishable from a real run (red-team, measured on node v24).

Non-zero was not enough. MEASURED: pointing the guard at a directory holding ONE of the ten test
files still returned 0 — a 10 -> 1 collapse (90 tests -> 3) reads exactly like a healthy run in
every number either runner prints. So both counts are RATCHETS against committed floors, and the
DROP case is as loud as the zero case.

Run immediately BEFORE the `node --test` step, in CI and in the pre-push hook. It asserts
DISCOVERY, not execution: the ``tests`` count here is a static count of ``test(`` declarations, and
node's own ``tests N`` line is the number to compare it against — they were equal at 90 when this
floor was committed (2026-07-26). If they ever diverge, that divergence is the finding.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # scripts/ is not a package (see _gate)

from _gate import report  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
JS_TESTS_DIR = REPO_ROOT / "tests" / "js"
PATTERN = "**/*.test.mjs"  # must stay identical to the glob in ci.yml + .pre-commit-config.yaml
_TEST_DECL = re.compile(r"^\s*(?:await\s+)?test\s*\(", re.MULTILINE)

# Committed floors, measured on the real tree 2026-07-26: 10 files, 90 tests (== node's `tests 90`).
SCOPE_FLOOR = 10  # files
MIN_JS_TESTS = 90  # individual `test(...)` declarations across those files


def discovered() -> list[Path]:
    if not JS_TESTS_DIR.is_dir():
        return []
    return sorted(JS_TESTS_DIR.glob(PATTERN))


def declared_tests(files: list[Path]) -> int:
    """How many ``test(...)`` cases the files declare — node's ``tests N``, counted statically."""
    total = 0
    for path in files:
        try:
            total += len(_TEST_DECL.findall(path.read_text(encoding="utf-8")))
        except OSError:
            continue  # unreadable file contributes nothing — the floor below catches the shortfall
    return total


def main() -> int:
    files = discovered()
    if not files:
        print(f"no JS test files matched {JS_TESTS_DIR / PATTERN} — the gate would scan nothing")
        return 1
    print(f"js tests discovered under {JS_TESTS_DIR}")
    if report(len(files), SCOPE_FLOOR, "js test files") != 0:
        return 1
    return report(declared_tests(files), MIN_JS_TESTS, "js test cases")


if __name__ == "__main__":
    sys.exit(main())
