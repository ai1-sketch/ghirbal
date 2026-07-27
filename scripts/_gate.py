"""One fail-closed report for every guard in ``scripts/`` (INV-4).

A gate that inspected NOTHING — or half of what it says it inspects — must never exit 0. Each guard
used to re-invent that rule and each got a different half of it wrong (measured): one refused a zero
scan but passed a PARTIAL one, one printed nothing at all on success so a shrinking scope was
invisible, one had no floor so a 10 -> 1 collapse in discovered files was indistinguishable from a
healthy run. The rule lives HERE now, once; a guard declares a number instead of a condition.

``SCOPE_FLOOR`` is a RATCHET, committed by the guard that owns it and measured on the real tree. A
silent drop is a red gate; a deliberate reduction is a reviewed diff in the same commit as the
deletion that caused it. It is a FLOOR, not the exact count — adding files must never be a chore.

Every ``scripts/check_*.py`` is required to declare one: ``tests/meta/test_gate_scripts.py``
enumerates the directory and fails on a guard that has no floor, so the next guard someone writes
cannot quietly re-open the class. This module is imported by path (``scripts/`` is not a package),
so each guard puts its own directory on ``sys.path`` before importing it.
"""

from __future__ import annotations


def report(scanned: int, floor: int, unit: str) -> int:
    """Print what was actually inspected; return 0 only if the scan met its committed floor."""
    if scanned < floor:
        print(
            f"gate scope COLLAPSED: inspected {scanned} {unit}, committed floor is {floor} — a "
            "move, rename or glob change switched part of this gate off (INV-4, no silent green)."
        )
        print("If the reduction is intended, lower the floor in the commit that causes it.")
        return 1
    print(f"inspected {scanned} {unit} (committed floor {floor})")
    return 0
