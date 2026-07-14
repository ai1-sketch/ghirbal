# 0018 — Front-end: ES-module structure, a single-sourced Py↔JS contract, and JS tests
- Status: Accepted
- Date: 2026-07-14

## Context
The build-free, no-CDN, offline UI (INV-1) grew as Phases 2–3 landed until `app.js` hit **437 lines**,
over the ≤400 file cap (`AGENTS.md` / R-CODE-5). Two structural weaknesses surfaced with it: (1) the
band/verdict **string vocabulary was duplicated** in Python (the `Band`/`Verdict` enums) and JavaScript
(hardcoded keys) with **no cross-check** — a rename on one side would silently mis-bucket or mislabel a
candidate; and (2) the JavaScript had **no automated tests**, so a UI regression was invisible until
someone opened the browser. Neither is a luxury for a tool meant to be adopted and modified by others.

## Decision
Keep the constraints (no build step, no CDN, offline) and fix all three within them.

1. **ES modules, no build.** `app.js` is split into single-concern modules under `static/js/`
   (`api, dom, state, vocab, bands, confirm, batch, results, evidence, export, contract, main`), loaded
   via `<script type="module" src="/static/js/main.js">`. Browsers resolve `import` natively — no
   bundler, no `node_modules` shipped. Every file is well under 400 lines and does one job (R-CODE-5).
   Pure, DOM-free logic (`bands`, `export`, `vocab`) is isolated so it is unit-testable off-DOM.

2. **The contract has ONE source: the server enums.** `create_app` injects `Band`/`Verdict` values into
   the page (`<meta name="ghirbal-bands|verdicts">`, alongside the CSRF token). At load, `contract.js`
   asserts the UI's label vocabulary (`vocab.js`) covers **every** injected value and that each band maps
   to **exactly one** section — a rename/addition in Python the UI forgot to mirror **throws loudly** at
   startup, never a silent drift. A pytest drift test (`test_frontend_contract.py`) enforces the same in
   **CI**, so it fails before shipping. The Arabic labels are UI copy and legitimately live in the
   front-end; what is single-sourced is the *value vocabulary*, and divergence can no longer be silent.

3. **JS tests via `node --test`.** Node is already present; its built-in test runner needs **zero
   dependencies and no `node_modules`**, so it fits the offline/no-build constraint. The security-critical
   JS-only logic — `export.csvCell/toCsv` (formula-injection + RFC-4180 + completeness) and `bands`
   (bucketing/order) — is unit-tested and wired into the local gate and CI. Logic that mirrors tested
   Python (`classify_band`) stays server-side; the browser remains the check for pure DOM rendering.

## Consequences
- The 400-line cap holds again, and the UI can grow by adding a module, not by fattening one file.
- A Py↔JS vocabulary drift is caught twice — loudly at runtime and in CI — never silently.
- The dangerous pure JS logic has a regression net; a break is located, not guessed.
- Cost stays honest: no bundler, no framework, no shipped `node_modules` — `node --test` is dev-only.
- Binary (PDF/DOCX) upload keeps its own future ADR + hard red-team (deferred — Phase 3.5).
