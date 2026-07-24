# 0030 — Enforcement is local git hooks until a GitHub remote exists

- Status: Accepted
- Date: 2026-07-24

## Context

The constitution promises mechanical enforcement: R-CI-5 [P0] wants a protected `main` with required
status checks, and Part XI item 1 states "Branch protection on main + a minimal green CI. Nothing
else is enforceable until merges are gated." `.github/workflows/ci.yml` is written and green-by-
construction, and `.pre-commit-config.yaml` lists hooks.

But none of it fires. The repo has **no git remote** — `git remote -v` is empty, `.git/config`
carries only `[core]`/`[user]`. A GitHub Actions workflow keyed `on: push / pull_request` has
therefore never executed anywhere: there is no forge to run it. And `.git/hooks/` held only the
stock `*.sample` files — `pre-commit install` had never been run, and `pre-commit` was not even in
the dev dependency group, so the hook framework could not be installed from the frozen lockfile
(F007). Every gate was honor-system: enforcement happened only when a human or agent voluntarily
ran the AGENTS.md gate — and the project has already lived that failure once (AGENTS.md records a
437-line file slipping through a subset local run, the exact miss an always-on gate exists to stop).

Adding the remote (and setting branch protection) is a founder action that happens **outside this
repository** — it cannot be done from a working tree. So the honest question this ADR answers is:
what is enforceable *inside* the repo, today, with no forge?

## Decision

**Until a GitHub remote exists, enforcement is the local git-hook gate, and it mirrors CI.**

1. `pre-commit` is added to `[dependency-groups] dev` in `pyproject.toml`, so the framework installs
   from the locked toolchain (`uv sync`) like every other dev tool. (Adding it re-locks `uv.lock`;
   that is expected and keeps R-CI-4's `uv sync --locked` green.)
2. `.pre-commit-config.yaml` declares `default_install_hook_types: [pre-commit, pre-push]`, so a
   single `pre-commit install` wires BOTH hook types. The two stages split by cost:
   - **commit stage (fast):** Ruff lint + format, the generic hygiene hooks (whitespace / EOF /
     YAML / TOML / large-file / `detect-private-key`), and the two stdlib-only guard scripts
     (`check_file_length`, `check_no_score_prompts`). No venv needed, sub-second.
   - **pre-push stage (heavy — mirrors `ci.yml`):** `check_no_cv_in_logs`, `check_core_purity`,
     `lint-imports`, `pyright`, `pytest --cov`, and `node --test`. This is the "full Pyright +
     architecture + unit + node --test at pre-push" that R-CI-7 already prescribes; here it is also
     the *only* mechanical gate, so it deliberately equals the CI job rather than a subset.
3. `ci.yml` stays written and correct (now with the Windows matrix, `--locked`, and the advisory
   security job) so that **the day the founder adds a remote, CI runs on the first push with zero
   further work**, and branch protection can then make it a required status check (R-CI-5).

`main`'s releasability is thus enforced by the pre-push hook today and by required status checks the
moment a remote exists — a continuous path, not a cliff.

## Alternatives considered

- **Delete `.pre-commit-config.yaml` and `ci.yml` because they don't run** — rejected. They are not
  aspirational fiction; they are ready infrastructure. Deleting them would throw away the exact work
  that makes "add a remote" a one-step action, and would leave enforcement at pure honor-system.
- **Rely on the founder to run the AGENTS.md gate by hand every time** — rejected. That is the
  honor-system the constitution explicitly names as non-enforceable (Part XI item 1), and it is the
  documented cause of the 437-line miss. A gate a human must remember to run is not a gate.
- **Keep the pre-push stage a light subset (types only), leave the rest to CI** — rejected *while
  there is no CI*. R-CI-7's "local hooks are convenience, not enforcement" holds only because CI
  repeats every hook; with no CI that premise is void, so the local gate must carry the full weight
  until a remote restores the redundancy.
- **A `commit-msg`/`commitlint` hook now** — deferred. Conventional-Commit linting is a pre-release
  target (Part VII toolchain reconciliation); it is not load-bearing for `main` releasability and is
  not added here.

## Consequences

- `pre-commit` joins the dev group and `uv.lock` is re-resolved to include it and its transitive
  deps — a one-time lock change, verified by `uv lock --check`.
- A contributor runs `pre-commit install` once; thereafter commits and pushes are gated mechanically
  without remembering the AGENTS.md command. The pre-push stage runs the real suite, so a push
  cannot outrun what CI would check.
- The gate is still **local**: a contributor can `--no-verify` past it, exactly as they can today.
  This ADR does not claim tamper-proof enforcement — it claims *mechanical, opt-out-only* enforcement
  in place of *opt-in-only* honor system, which is the strongest property achievable with no forge.
- The residual — protected `main` with **required** status checks that cannot be bypassed — remains
  open and is owned by the founder's out-of-repo action of adding the GitHub remote. When that lands,
  `ci.yml` (fast-checks on Ubuntu + Windows, plus the advisory security job) runs unchanged and this
  ADR's local-hook regime becomes the belt to CI's suspenders.
