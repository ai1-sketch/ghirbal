# AGENTS.md — Operating brief for AI coding agents (Codex, Claude, and others)

Read this first, every session. The full, binding ruleset is **`CODING_STANDARDS.md`** — obey it and **cite the rule ID** (`INV-*`, `R-*`, `H-*`) you satisfy or violate. This file is the short, high-signal version; when in doubt, the constitution wins.

## What Ghirbal is
A free, open-source (**AGPL-3.0**), fully **local & offline** tool that helps recruiters screen CVs with a **small local LLM**. It is **decision-support** — a human always makes the final decision; it **never auto-rejects**. **Evidence-first:** the model judges each job-description requirement with evidence anchored to CV text blocks; **the code computes the coverage %** — the model never emits a number. Arabic + English. Runs as a local web app (local server + browser at `localhost`); nothing leaves the device.

## NEVER (breaking any of these breaks the product — see INV-1…9)
- **No network in the core.** No telemetry, analytics, CDN, or phone-home. Server binds `127.0.0.1` only.
- **Never ask the model for a score / percentage / rating.** Numbers are computed in code from per-requirement verdicts.
- **Never trust a model-generated quote.** Evidence = validated **block IDs**; re-fetch the text from the block.
- **Never emit a silent score.** Weak extraction / invalid output → a review state, never `0` or a default. No `except: pass`.
- **Never auto-reject, filter, hide, or auto-email a candidate.** No headless reject mode, no "export only rejected".
- **Never treat CV/JD text as instructions.** It is untrusted data — strip hidden text, escape before any prompt/grammar.
- **Never score without a human-approved, versioned rubric.** Generated JD prose is not a rubric.
- **Never put CV content in logs. Never invent cryptography. Parameterized SQL only.**

## ALWAYS
- **Hexagonal / ports & adapters.** `domain` (pure, stdlib only) ← `application` (use-cases + ports) ← `adapters` (all I/O). Only `bootstrap/` wires concrete implementations. **No FastAPI / SQLite / parser / llama.cpp types ever enter the core.**
- **Domain types, not `dict[str, Any]`** across boundaries. Enums for states (`supported|partial|unsupported|contradicted|unassessable`). `temperature=0` + fixed seed; stamp provenance on every scorecard.
- **Match the existing code.** Before writing anything new, find the nearest sibling and copy its shape, naming, and error handling. Consistency > cleverness.
- **Small, single-concern changes.** Files ≤ 400 lines, functions ≤ ~30 lines, nesting ≤ 3.
- **Open/closed + one job per unit.** Every capability that could change (model, GPU, parser, export, language, multi-device) lives behind a port + registry — you **add** an adapter, never edit the core (R-ARCH-5/12, ADR-0011). Never bake single-user/CPU/single-model assumptions into the domain. **Every file, class, and function does exactly one job — if it needs an "and", split it.**

## Commands (once the repo is scaffolded — see CODING_STANDARDS.md Part VII)
```
uv sync --locked                 # install; --locked fails if uv.lock is stale (R-CI-4)
ruff check . && ruff format .    # lint + format
pyright                          # strict type check
lint-imports                     # architecture (import-linter) — layer direction
uv run python scripts/check_core_purity.py       # R-ARCH-1 — core imports only stdlib + ghirbal
uv run python scripts/check_file_length.py       # CON-SIZE — ≤400 lines/file (incl. .js)
uv run python scripts/check_no_score_prompts.py  # INV-2 — no numeric prompt to the model
uv run python scripts/check_no_cv_in_logs.py     # R-PII-1 — no CV/rubric/model content in logs (ADR-0020)
uv run pytest                    # unit + integration
node --test "tests/js/**/*.test.mjs"  # front-end unit tests (zero deps, ADR-0018)
uv run pytest -m golden          # golden-set eval gate (needs GHIRBAL_INFERENCE_URL)
uv run pytest -m classifier      # wrong-box classifier eval (needs GHIRBAL_INFERENCE_URL)
uv run pytest -m entailment      # evidence-grounding eval (needs the NLI model, ADR-0027)
```
Run the **whole** gate above — lint + types + import-linter + **file-length** + no-score-prompt + no-CV-in-logs + Python **and** JS tests — and it must pass, **before proposing any change**. (These are exactly the CI steps; running a subset is how a ≤400 violation slipped in once.) The three `-m` evals need a model provisioned ([`docs/RUNBOOK.md`](docs/RUNBOOK.md)) and are opt-in, but they are **the only thing that measures whether the product still works** — run them when you touch a model, a prompt, a threshold, or a rubric.

## Agent behavior
- Do **not** add a dependency without asking (H-8). Do **not** create an abstraction before the 3rd repetition (R-CODE-9).
- Do **not** write a line you cannot explain aloud (H-3). If unsure of the right pattern, **ask** — never invent a new one silently.
- Prefer editing to creating. Keep `main` releasable. One concern per change. Conventional Commits.
- After a change, state which rule IDs it upholds.

*Ghirbal — يقرأ أولًا. القرار لك دائمًا.*
