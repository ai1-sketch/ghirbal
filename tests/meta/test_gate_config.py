"""The workflow and hook config must keep the properties they were hardened for (R-CI-3, INV-4).

.github/workflows/ci.yml is the ONLY gate the day this repo gets a public remote, and today a
one-line deletion in it is invisible: the mutation audit restored `continue-on-error: true` on the
gitleaks step, reverted the concurrency key, deleted both `timeout-minutes` and removed the
js-discovery step, then ran the guard tests — 55 passed. Nothing in the repo parsed the workflow.
Same for .pre-commit-config.yaml: `--locked` stripped from all nine entries, every
`stages: [pre-commit]` pin removed and two hooks deleted changed no test result.

gates.toml + tests/meta/test_gates_armed.py cover which controls EXIST. This file covers the
PROPERTIES of how they run — the parts that decide whether a control that exists actually bites.

The reader is a deliberate minimal line scanner, not a YAML parser: adding a YAML dependency to
test a gate is what H-8 exists to stop, `check-yaml` already validates the syntax, and step/job
shape in a GitHub workflow is fixed by GitHub's own schema.
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_CI = (_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
_HOOKS = (_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
_CI_LINES = _CI.splitlines()


def _step_blocks() -> list[list[str]]:
    """The workflow's steps, each as its own list of lines (a step starts at `      - `)."""
    blocks: list[list[str]] = []
    for line in _CI_LINES:
        if line.startswith("      - "):
            blocks.append([line])
        elif blocks and line.startswith("        "):
            blocks[-1].append(line)
        elif line.strip() and not line.startswith("       "):
            blocks.append([])  # a new job/section closes the current step
    return [block for block in blocks if block]


_JOB_KEY = re.compile(r"^  ([A-Za-z_][A-Za-z0-9_-]*):\s*$")


def _job_blocks() -> dict[str, list[str]]:
    """{job name: its lines} — the 2-space-indented keys under `jobs:` (comments skipped)."""
    jobs: dict[str, list[str]] = {}
    current: str | None = None
    in_jobs = False
    for line in _CI_LINES:
        if line.rstrip() == "jobs:":
            in_jobs = True
        elif in_jobs and (match := _JOB_KEY.match(line)) is not None:
            current = str(match.group(1))
            jobs[current] = []
        elif current is not None:
            jobs[current].append(line)
    return jobs


def _index_of(needle: str) -> int:
    return next(i for i, line in enumerate(_CI_LINES) if needle in line)


def test_the_secret_scan_blocks_and_is_not_advisory() -> None:
    # A committed secret is caused only by the change in front of you and is irreversible the moment
    # this repo gets a public remote — the exact transition this workflow is waiting for. The
    # advisory exception is pip-audit's alone (a new CVE can appear overnight in a correct pin).
    steps = [block for block in _step_blocks() if any("gitleaks" in line for line in block)]
    assert steps, "the gitleaks step is gone — CI no longer scans for committed secrets"
    for block in steps:
        assert not [line for line in block if "continue-on-error" in line], (
            "gitleaks was made advisory again; an advisory secret scan is a scan whose finding "
            "does not stop the push that leaks the secret (R-SEC-1)"
        )


def test_the_advisory_exception_is_scoped_to_pip_audit() -> None:
    # The inverse: `continue-on-error` may appear ONLY on the two pip-audit steps, so the exception
    # cannot spread to a step that must block.
    advisory = [block for block in _step_blocks() if any("continue-on-error" in ln for ln in block)]
    assert advisory, "the advisory pip-audit steps are gone"
    for block in advisory:
        assert any("pip-audit" in line for line in block), f"unexpected advisory step: {block[0]}"


def test_every_job_declares_a_timeout() -> None:
    # A wedged test (a 120s inference wall, a black-holed probe, a deadlocked drain thread) inherits
    # GitHub's SIX-HOUR default and burns the runner with no output.
    jobs = _job_blocks()
    assert jobs, "no jobs parsed from ci.yml"
    missing = [
        name for name, lines in jobs.items() if not any("timeout-minutes" in ln for ln in lines)
    ]
    assert not missing, f"jobs without timeout-minutes: {missing}"


def test_the_concurrency_group_is_event_aware() -> None:
    # `github.ref` is refs/heads/<branch> on push but refs/pull/<n>/merge on pull_request, so keying
    # on it alone put the two events in DIFFERENT groups and the promised cancellation never
    # happened — two runners burned on the same commit, silently (red-team).
    assert "github.event.pull_request.number" in _CI
    assert "cancel-in-progress: true" in _CI


def test_js_discovery_runs_before_the_js_suite() -> None:
    # `node --test <glob>` exits 0 on zero matches. The discovery guard is only a gate if it runs
    # FIRST; after the suite it would report on a run that already passed vacuously.
    assert _index_of("check_js_tests.py") < _index_of("node --test")


def test_the_workflow_pins_its_own_toolchain() -> None:
    # The runner image moves under you: an unpinned uv/node/python means the gate that type-checks
    # for 3.12 can execute on whatever the image ships today (C19 — a mutable name for an input).
    for pin in ('version: "0.11.7"', 'node-version: "22"', 'python-version: "3.12"'):
        assert pin in _CI, f"ci.yml no longer pins {pin!r}"


def test_the_workflow_token_is_least_privilege() -> None:
    assert "permissions:\n  contents: read" in _CI


def test_every_external_executable_is_SHA_pinned_or_its_deferral_is_written_down() -> None:
    # C19, the half that can be closed today. `actions/checkout@v4` and `rev: v4.6.0` are MOVABLE
    # git tags for code that executes on the machine holding real CV data, and `uvx pip-audit` has
    # no version at all. Pinning them by SHA is a build-release milestone (the repo says so in two
    # TODOs), so what is enforced here is that the deferral is DECLARED: a reference that is neither
    # SHA-pinned nor covered by a written TODO in its own file is a red gate, which is what stops
    # the next unpinned executable from arriving silently.
    for text, name in ((_CI, "ci.yml"), (_HOOKS, ".pre-commit-config.yaml")):
        movable = [
            line.strip()
            for line in text.splitlines()
            if (line.strip().startswith(("- uses:", "uses:", "rev:")) or "uvx " in line)
            and "@" + "sha256" not in line
            and len(line.strip().split("@")[-1]) != 40
        ]
        assert not movable or "TODO (build-release)" in text, (
            f"{name} references {movable} by a MOVABLE name and no longer records why "
            "(the `TODO (build-release): pin ...` note is the declaration)"
        )


def test_every_uv_hook_asserts_the_lock_instead_of_rewriting_it() -> None:
    # Bare `uv run` SILENTLY REWRITES uv.lock to match a drifted pyproject.toml — it repairs
    # R-CI-4's own evidence in the working tree and pushes an inconsistent pair (red-team).
    bare = [
        line.strip()
        for line in _HOOKS.splitlines()
        if line.strip().startswith("entry:") and "uv run" in line and "--locked" not in line
    ]
    assert not bare, f"hook entries use bare `uv run`: {bare}"


def test_no_hook_runs_a_bare_interpreter_off_the_PATH() -> None:
    # MEASURED: three guards ran as `entry: python scripts/...`, i.e. on whatever CPython came first
    # on PATH (3.14.4 here, while ruff/pyright/ci.yml all say 3.12) and without the project
    # installed — an external input addressed by a mutable NAME rather than the locked one (C19).
    loose = [
        line.strip()
        for line in _HOOKS.splitlines()
        if line.strip().startswith("entry:")
        and "scripts/" in line
        and "uv run --locked" not in line
    ]
    assert not loose, f"hook entries invoke a guard outside the lock: {loose}"


def test_the_hook_config_declares_both_install_types() -> None:
    assert "default_install_hook_types: [pre-commit, pre-push]" in _HOOKS
