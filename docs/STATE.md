# Ghirbal — Current State
_Last updated: 2026-07-14_

## Phase
**Full product built, red-teamed twice, and fully green.** Concept, identity, and all rules are locked. The complete vertical slice (ingest → score → persist → HTTP → evidence-first UI), all three input formats (text/PDF/DOCX), and the real llama.cpp inference backend (config-gated) are done. Every gate passes — ruff, pyright (strict on `src`), import-linter (both contracts KEPT), the invariant guards — and **67 tests** pass at **96% branch coverage**. The one piece left for end-to-end is the real model, which is founder-blocked on the GGUF file.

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
- **Red-team gate passed:** 3 lenses (correctness/security/simplicity) attacked the scaffold; **all 8 findings fixed** — offline guard now covers connect/connect_ex/UDP-sendto/DNS; coverage is crash-proof fail-closed (rejects negative weights); host is loopback-validated; the FastAPI app has TrustedHost + CSP/nosniff; pyright (strict on src) is wired.
- **Scaffold committed:** `8859ddd` (root commit on `main`, 68 files) + `.gitattributes` (LF) + local git identity.
- **Scoring core built (the slice's brain):** `score_cv(blocks, rubric, backend) → Scorecard` with domain models (`Block`, `Requirement`/`Rubric`, `ScoredRequirement`/`Scorecard`/`Provenance`). Validates block-ID anchors (INV-3), computes coverage in code (INV-2), fails closed on malformed output (INV-4), flags must-have gaps without rejecting (INV-5), refuses an unapproved rubric (INV-8) — all via the Fake backend. **20 tests pass, all gates green (incl. pyright strict).** (Not yet committed.)

- **Ingestion wired to scoring (end-to-end):** `DocumentParser` port + `TextDocumentParser` (real, dependency-free) + `FakeDocumentParser` + a contract-test suite + `segment_blocks` (text → id-addressed blocks). The `analyze_cv(request, parser, backend)` use-case parses a text CV and scores it. **24 tests pass, all gates green.** PDF (pymupdf) / DOCX adapters slot in behind the same port later.

- **Persistence:** `ScorecardRepository` port + `SqliteScorecardRepository` (forward-only checksummed migrations on open, append-only immutable rows, `foreign_keys`/`busy_timeout`/WAL pragmas, schema-versioned JSON payload + key columns) + `InMemoryScorecardRepository` fake + a contract-test suite (save→get round-trip, distinct ids, missing→None). **30 tests pass, all gates green.**

- **HTTP wiring:** `analyze_and_store` use-case + FastAPI endpoints (`POST /analyze`, `GET /scorecard/{id}`, `GET /health`) with injected ports, localhost-locked (TrustedHost + CSP), Pydantic DTOs, composition wiring.
- **Local UI:** a single-page, build-free, no-CDN, RTL-Arabic, **evidence-first** UI (per-requirement verdicts + anchors are the hero, the coverage % is secondary, a review banner leads) served with a strict same-origin CSP.
- **Bug found by RUNNING the real app (not unit tests):** `SqliteScorecardRepository` was used across uvicorn's worker threads → 500. Fixed (`check_same_thread=False` + a serializing lock, R-DATA-3) and locked with a real-SQLite-through-API regression test.
- **Live-verified:** the wired server boots (uvicorn); `/health`, `/`, `/static/*`, and `POST /analyze` all work end-to-end (fail-closed visible when the model returns nothing); the UI renders in the browser. **39 tests, all gates green.**

- **Red-team gate on the full slice (3 lenses):** 16 findings; **14 fixed, 2 consciously deferred.** Headline: evidence is now the persisted + rendered **claim TEXT**, not opaque block ids (INV-3 actually delivered). Also: reject duplicate requirement ids (INV-8) and negative/NaN weights (INV-4); defensive scorecard read → typed `CorruptScorecard` not a 500 (INV-9); idempotent/checksummed/single-row migrations (R-DATA-1); Origin check + settings-sourced TrustedHost (R-SEC-1); CV size budget + zero-width/bidi stripping (R-SEC-2/INV-7); a CI branch-coverage gate at 96% (R-TEST-4). **49 tests, all gates green.**

- **PDF adapter (ADR-0012):** `PdfDocumentParser` (pypdfium2 text-layer extraction, byte budget, fail-closed on scanned/corrupt PDFs) + `RegistryDocumentParser` (routes by extension) wired in composition. **Proved the extensibility seam: a new format was a new adapter + one registry entry + an ADR, ZERO core change** (import-linter confirmed the layers held). **56 tests, all gates green.**

- **DOCX adapter:** `DocxDocumentParser` (python-docx; paragraph + table-cell text; fail-closed on empty/corrupt; text-boxes/headers a documented gap) registered in composition. **Input surface complete (text/md + PDF + DOCX)** — three parsers behind one port, three ADR-0011 proofs. **60 tests, all gates green.**

- **Real inference backend (ADR-0013):** `LlamaCppBackend` — an HTTP client for a local `llama-server` over **loopback** (INV-1), greedy + seeded decoding (INV-6), GBNF-grammar passthrough (INV-7), provenance-stamped results, and every transport/protocol failure mapped to a typed fail-closed error (`BackendUnavailable`/`BackendTimeout`/`InvalidBackendResponse`, INV-4). **Config-gated** in composition (`inference_url` set → real, else fake); settings validate the URL is loopback. Fully unit-tested against a **mocked HTTP transport** (no model, no network). Going live is now `llama-server -m <gguf>` + `GHIRBAL_INFERENCE_URL`. **67 tests, all gates green.**

- **Scoring prompt + per-request GBNF grammar (ADR-0014):** `build_grammar` (one fixed JSON object per requirement in order; `requirement_id`/`verdict`/`block-id` all **closed literal alternations** → a number is *underivable* (INV-2 structural) and an anchor can only be a real block id (INV-3 structural); two-layer id escaping (INV-7); verdicts derived from the enum) + `build_prompt` (static guard-clean bilingual asset `judge.v1.txt`; untrusted text stripped/flattened/fence-neutralized; injected by splitting the template, not scanning data) + `max_tokens` sized to worst-case. **Fixed a live bug: `score_cv` passed NO grammar, so the whole constraint was inert.** Designed + adversarially verified by 3 model families (10-agent Claude workflow with a 5-lens verify pass — all HOLDS; Fable 5; Codex ran out of budget). A follow-up red-team of the *implementation* found + fixed 2 INV-7 gaps (a 4+ `<` fence-run bypass; invisibles the old denylist missed → now a `Cf`/`Cc` category allowlist) + 2 secondary issues. **105 tests, all gates green (incl. the INV-2 prompt guard).**

- **Multi-input rubric assembly — Increment A, slice 1 (ADR-0015/0016):** `assemble_rubric(drafts)` (pure domain fold: one rubric from ≥1 sources, must-have first, ids `R1..Rn`, content-hashed version, `approved=False` always — INV-8; `EmptyRubric` on empty; **no dedup** — the human gate is the dedup surface, R-CODE-9) + `RequirementDraft` + `RubricSource` on `Requirement` (additive; scoring stays blind) + `must_have_drafts` (typed text → drafts, blanks dropped). **KILL fix:** `compute_coverage` now flags `must_have_gap` on ANY must-have not `supported` (incl. `partial`/`unassessable`) — a hard gate not clearly met must reach the human. **117 tests, all gates green.**

- **Multi-input security hardening + server-side approval — KILL-1 CLOSED (Fable-validated expand-and-contract, all live/browser-verified):** **FIX-6** (reject null-Origin mutations) · **C1/FIX-3** (`ParseResult{blocks, injection_suspected}`; an injection-crafted CV → `needs_review`, never a silent strong fit; shared `FENCE_RUN`) · **C2** (per-process **CSRF token**, Origin+token required) · **C3** (`RubricStore` port + SQLite adapter + memory fake + contract suite; content-hash version, PENDING/approve, idempotent; migrations v2) · **C4** (`POST /rubric` assemble→pending + `.../approve`; `create_rubric`; ports in `_Deps`) · **C5** (`/analyze` accepts a `rubric_version`, dual-contract) · **C6** (UI migrates to prepare→approve→analyze; `approved` checkbox gone — **browser-verified**) · **C7!** (inline rubric + client `approved` **dropped from the wire**). **The INV-8 hole is closed and server-enforced** — live-verified: the old inline `approved:true` attack → 422, the secure flow → 200. **146 tests, all gates green.**

## In progress
- **Phase 2 (batch) + Phase 3 (the drop-and-read UX)** — next: a batch use-case + `POST /batch` (N CVs vs one approved rubric, coarse `done/total` poll, an unparseable CV → a first-class needs-review row) · the **drop-data canvas** (JD/must-haves + CV files) · the **3-band results view** (strong / needs-review / must-have-gap — a `groupBy` over booleans already on the scorecard) · full-roster export (never a shortlist that erases the rest). Deferred to Increment B: **JD→requirements extraction** (behind the existing model port) + the protected-attribute detector.
- **Scoring-model side (unchanged, founder-blocked):** the GGUF + the 3 validation gates; a `llama-server` supervisor (R-RUN-2); a golden-set eval for verdict accuracy / anchor precision.

## Next (1–3 steps)
1. **Golden-set eval** (`pytest -m golden`): the grammar guarantees *shape*, not *accuracy* — measure per-verdict confusion vs. gold, anchor precision, and an `unassessable`-rate ceiling. Add adversarial-injection CVs (verdicts must not flip). Needs the model + labeled Gulf CVs (founder).
2. **`llama-server` process supervisor** (R-RUN-2): start/health/restart the model process (+ Windows job-object cleanup) so the app owns the model lifecycle instead of the operator.
3. **Packaging:** a one-command local launcher (boot server + open browser) so a non-technical recruiter can run it.
- **Founder-side, blocks end-to-end:** the GGUF model + the three validation gates (Arabic bake-off at ship quant, GGUF license, throughput POC) — need real hardware + real Gulf CVs.

## Open questions / blockers
- Final tagline: keep «يقرأ أولًا · القرار لك دائمًا» (current) vs the earlier "مساعد الريكروتر الأول". *(Leaning: keep the current one.)*
- Bake-off result will confirm the ship model + quant (Q4 vs Q5/Q6) — not yet run.
- Fairness-sample sizing (a batch-scaled stratified sample, not exactly 3).

## Resume in 5 minutes
Ghirbal is a **local, offline, evidence-first CV-review tool** (decision-support, never auto-rejects). The **full product is built and green** — 7 commits, **67 tests, 96% coverage**: ingest → score → persist → HTTP → evidence-first UI, three input formats (text/PDF/DOCX), and a **config-gated real llama.cpp backend**. Read [`PROJECT.md`](PROJECT.md) for *what*, [`adr/`](adr/) (0001–0013) for *why*, [`CODING_STANDARDS.md`](../CODING_STANDARDS.md) for *how*. Work runs via the **team** in [`team/CHARTER.md`](../team/CHARTER.md); a 3-lens **red team** gates anything significant. The next action is the **real scoring prompt + GBNF grammar** (§Next); the last mile (real model, end-to-end) is founder-blocked on the GGUF + validation gates.
