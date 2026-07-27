"""Fail a push that silently disabled part of the gate with ``SKIP=`` (R-CI-7, ADR-0030, INV-4).

The repo's honest-limits sentence named ``--no-verify`` as THE bypass. pre-commit has a second,
quieter one: ``SKIP=core-purity,pytest git push`` disables individual hooks while every other hook
still reports green, so the push looks fully gated and is not. ``--no-verify`` at least announces
itself in the command; ``SKIP`` can sit in a shell profile.

This guard cannot be a guarantee and does not pretend to be one — its own id can be added to the
SKIP list, and ``--no-verify`` skips it with everything else. What it removes is the SILENT case:
a partial gate now has to be a deliberate, visible second step.

Runs at pre-push, where the heavy gate lives.
"""

from __future__ import annotations

import os
import sys

# This guard inspects an environment variable, not a file set, so there is no scan to ratchet.
# Declared explicitly because tests/meta/test_gate_scripts.py requires every guard in this
# directory to state one or the other — a guard with neither is how a silent no-op ships (INV-4).
SCOPE_EXEMPT_REASON = "inspects the SKIP environment variable; it has no file scope to ratchet"
_SKIP = "SKIP"


def skipped_hooks() -> list[str]:
    return [name.strip() for name in os.environ.get(_SKIP, "").split(",") if name.strip()]


def main() -> int:
    skipped = skipped_hooks()
    if skipped:
        print(f"{_SKIP} disables {len(skipped)} hook(s) for this run: {', '.join(skipped)}")
        print("A partially-gated push is refused. Unset SKIP, or push from a clean shell.")
        return 1
    print("no hook is disabled by SKIP — the full gate is running")
    return 0


if __name__ == "__main__":
    sys.exit(main())
