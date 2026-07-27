"""The gate inventory in gates.toml must match what the two runners actually run (R-CI-3, INV-4).

Nothing in this repo used to read .github/workflows/ci.yml or .pre-commit-config.yaml. Measured: the
workflow's gitleaks step was made non-blocking again, both `timeout-minutes` were deleted, the
concurrency key was reverted and the js-discovery step removed — and `uv run pytest` reported
exactly the same result. The same for the hook config: `--locked` stripped from all nine entries,
every `stages: [pre-commit]` pin removed, two hooks deleted; no test noticed. A control you can
delete in one line, with every gate still green, is not a control.

So gates.toml is the inventory and this file is its reconciliation, in BOTH directions: a row whose
command has vanished from a runner fails here, and a control added to a runner with no row fails
here too — the second half is what stops the inventory from decaying into a stale inclusion list.

The two config readers below are DELIBERATELY minimal line scanners, not a YAML parser: adding a
YAML dependency for a gate test is exactly the "one more dependency" H-8 exists to stop, the
`check-yaml` hook already validates the syntax, and what these assert is the presence of declared
facts in a file whose shape is fixed by pre-commit's and GitHub's own schemas.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_GATES = _ROOT / "gates.toml"
_CI = _ROOT / ".github" / "workflows" / "ci.yml"
_HOOKS = _ROOT / ".pre-commit-config.yaml"

_CI_TEXT = _CI.read_text(encoding="utf-8")
_HOOKS_TEXT = _HOOKS.read_text(encoding="utf-8")
_GATE_ROWS: list[dict[str, Any]] = tomllib.loads(_GATES.read_text(encoding="utf-8"))["gate"]


def _hook_blocks(text: str) -> dict[str, list[str]]:
    """{hook id: its stripped body lines}. `- repo:` closes the current block."""
    blocks: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("- repo:"):
            current = None
        elif stripped.startswith("- id:"):
            current = stripped.removeprefix("- id:").strip()
            blocks[current] = []
        elif current is not None and stripped:
            blocks[current].append(stripped)
    return blocks


_BLOCKS = _hook_blocks(_HOOKS_TEXT)
_IDS = [row["id"] for row in _GATE_ROWS]


def _ids(rows: list[dict[str, Any]]) -> list[str]:
    return [row["id"] for row in rows]


@pytest.mark.parametrize("row", _GATE_ROWS, ids=_IDS)
def test_every_inventoried_ci_command_is_still_in_the_workflow(row: dict[str, Any]) -> None:
    if not row["ci_command"]:
        pytest.skip("declared as having no CI counterpart; the gap test below checks the reason")
    assert row["ci_command"] in _CI_TEXT, (
        f"gates.toml row {row['id']!r} ({row['rule']}) claims ci.yml runs {row['ci_command']!r}, "
        "and it does not — a control was deleted from the workflow, or the row is stale"
    )


@pytest.mark.parametrize("row", _GATE_ROWS, ids=_IDS)
def test_every_inventoried_hook_is_still_declared_at_its_stage(row: dict[str, Any]) -> None:
    if not row["hook_stage"]:
        pytest.skip("declared as not being a git hook; the gap test below checks the reason")
    body = _BLOCKS.get(row["id"])
    assert body is not None, f"hook {row['id']!r} is inventoried but absent from {_HOOKS.name}"
    # `stages: [pre-push]  # why` — the trailing comment is prose, the list is the claim.
    declared = [line.split("#", 1)[0].strip() for line in body if line.startswith("stages:")]
    if row["hook_stage"] == "both":
        assert not declared, f"{row['id']}: inventoried for both stages but pins {declared}"
    else:
        assert declared == [f"stages: [{row['hook_stage']}]"], (
            f"{row['id']}: inventoried at {row['hook_stage']!r}, config says {declared}. The "
            "mutating hygiene hooks MUST stay pre-commit-only: at pre-push their fix cannot enter "
            "the commits being pushed, it just dirties the tree and fails the push (red-team)."
        )
    if row["hook_entry"]:
        entries = [line for line in body if line.startswith("entry:")]
        assert entries and row["hook_entry"] in entries[0], f"{row['id']}: entry is {entries}"


@pytest.mark.parametrize("row", _GATE_ROWS, ids=_IDS)
def test_a_control_missing_from_a_runner_carries_a_written_reason(row: dict[str, Any]) -> None:
    # The finding this whole file exists for: five hygiene controls lived only in the hook config
    # and nothing recorded that CI has no counterpart. A missing runner is allowed; a missing
    # SENTENCE is not (C01 — enforcement asserted in prose with nothing that can falsify it).
    if row["ci_command"] and row["hook_stage"]:
        pytest.skip("present in both runners")
    assert row["gap"].strip(), (
        f"{row['id']!r} is absent from a runner and gives no reason. Write WHY in gates.toml's "
        "`gap` — an undocumented one-sided control is how the two runners drift apart."
    )


@pytest.mark.parametrize("row", _GATE_ROWS, ids=_IDS)
def test_a_named_negative_test_exists_and_holds_tests(row: dict[str, Any]) -> None:
    if not row["negative_test"]:
        pytest.skip("no negative test claimed for this control")
    path = _ROOT / row["negative_test"]
    assert path.is_file(), f"{row['id']}: negative test {row['negative_test']} does not exist"
    assert "def test_" in path.read_text(encoding="utf-8")


def test_every_hook_in_the_config_is_inventoried() -> None:
    # The reverse direction, and the half that keeps the inventory honest: a control ADDED to a
    # runner without a row would otherwise leave gates.toml a shrinking, stale inclusion list (C18).
    assert sorted(_BLOCKS) == sorted(row["id"] for row in _GATE_ROWS if row["hook_stage"])


def test_every_guard_script_the_workflow_runs_is_inventoried() -> None:
    ci_commands = [row["ci_command"] for row in _GATE_ROWS]
    referenced = {
        token
        for line in _CI_TEXT.splitlines()
        for token in line.split()
        if token.startswith("scripts/") and token.endswith(".py")
    }
    assert referenced, "no scripts/ guard runs in ci.yml at all — the workflow was gutted"
    assert not [name for name in referenced if name not in ci_commands]


def test_every_guard_script_the_hooks_run_is_inventoried() -> None:
    hook_entries = [row["hook_entry"] for row in _GATE_ROWS]
    referenced = {
        token
        for line in _HOOKS_TEXT.splitlines()
        if line.strip().startswith("entry:")
        for token in line.split()
        if token.startswith("scripts/") and token.endswith(".py")
    }
    assert referenced, "no scripts/ guard runs as a hook at all — the config was gutted"
    assert not [name for name in referenced if name not in hook_entries]
