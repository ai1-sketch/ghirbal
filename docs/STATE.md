# Ghirbal — Current State
_Last updated: 2026-07-14_

## Phase
**Walking-skeleton scaffold built, red-teamed, and fully green.** Concept, identity, and all rules are locked. The hexagonal skeleton passes every gate — ruff, pyright (strict on `src`), import-linter (both contracts KEPT), the invariant guard scripts — and **14 tests** pass.

## Done
- Concept fully evaluated from 4+ angles and stress-tested by adversarial review (Codex `gpt-5.6-sol` + assistants + Fable). All major decisions made and recorded as ADRs (see [`adr/`](adr/)).
- Identity locked: **Ghirbal / غِربال**, tagline «يقرأ أولًا · القرار لك دائمًا».
- Engineering constitution written: [`CODING_STANDARDS.md`](../CODING_STANDARDS.md).
- AI-agent rule files: [`AGENTS.md`](../AGENTS.md) + [`CLAUDE.md`](../CLAUDE.md).
- Documentation governance: [`DOCUMENTATION_STANDARDS.md`](DOCUMENTATION_STANDARDS.md).
- Self-describing docs created: [`README.md`](../README.md), [`PROJECT.md`](PROJECT.md), this file, and the ADR log (0001–0011).
- **Team operating system set up:** [`team/CHARTER.md`](../team/CHARTER.md) (roster, formations, decision protocol, red-team gate, memory protocol) + 15 reusable agent definitions in `.claude/agents/` (12 specialists + 3 red team) + the per-role memory protocol in `team/memory/`.

## Done (scaffold)
- Repo initialized (git, branch `main`), hexagonal layout under `src/ghirbal/` (domain/application/adapters/bootstrap), `uv` project + deps installed.
- Tooling green: `ruff` (lint+format), `import-linter` (both contracts **KEPT**: pure domain + hexagonal layers), the 400-line and no-score-prompt guard scripts, a `.github/workflows/ci.yml`, pre-commit config.
- First real domain logic + tests: `compute_coverage` (in-code scoring, unassessable≠0, fail-closed, must-have flag) + the autouse offline network guard + the `InferenceBackend` port with a `FakeInferenceBackend` adapter and a contract-test suite (the reference seam pattern).
- **Red-team gate passed:** 3 lenses (correctness/security/simplicity) attacked the scaffold; **all 8 findings fixed** — offline guard now covers connect/connect_ex/UDP-sendto/DNS; coverage is crash-proof fail-closed (rejects negative weights); host is loopback-validated; the FastAPI app has TrustedHost + CSP/nosniff; pyright (strict on src) is wired. **14 tests pass, all gates green.**

## In progress
- Scaffold complete and hardened. Repo is initialized (git, `main`) but **not yet committed** — first commit pending. Awaiting the go for the first vertical slice.

## Next (1–3 steps)
1. **First commit** of the green scaffold (Conventional Commit), then the deferred build-release hardening: commit `uv.lock`, pin CI actions by SHA, add SBOM/license-gate.
2. **The three validation gates** before deep build: Arabic bake-off at the ship quant (Gemma 4 E2B/E4B vs Qwen3.5-4B on real Gulf CVs), license verification of the exact GGUF, a multi-call throughput POC on target hardware.
3. **First vertical slice:** ingest one text PDF → blocks → one narrow scoring call → coverage % → stored scorecard → a minimal UI view. Fail-closed, with the golden-set gate wired from day one.

## Open questions / blockers
- Final tagline: keep «يقرأ أولًا · القرار لك دائمًا» (current) vs the earlier "مساعد الريكروتر الأول". *(Leaning: keep the current one.)*
- Bake-off result will confirm the ship model + quant (Q4 vs Q5/Q6) — not yet run.
- Fairness-sample sizing (a batch-scaled stratified sample, not exactly 3).

## Resume in 5 minutes
Ghirbal is a **local, offline, evidence-first CV-review tool** (decision-support, never auto-rejects) — the concept and all rules are locked. Read [`PROJECT.md`](PROJECT.md) for *what*, [`adr/`](adr/) for *why*, and [`CODING_STANDARDS.md`](../CODING_STANDARDS.md) for *how*. Work runs via the **team** in [`team/CHARTER.md`](../team/CHARTER.md): Claude orchestrates, specialists live in `.claude/agents/`, and a 3-lens **red team** gates anything significant. The code isn't started; the next action is **scaffolding the repo** and the **three validation gates** above.
