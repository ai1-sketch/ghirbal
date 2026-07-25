# Ghirbal — Engineering Constitution

> Synthesized from five independent expert reviews (Codex `gpt-5.6-sol` + four assistants) that converged strongly. This is the ruleset for every human and AI assistant working on this repo. When you work here, cite the rule ID you satisfy or violate.
>
> **Two kinds of rules:**
> - **Invariants (INV-*)** — the product's promises (privacy, scoring integrity, safety). Breaking one breaks the product. **Never** waived — not "temporarily", not "for the demo".
> - **Rules (R-*)** — engineering guardrails that keep the codebase coherent, robust, and modifiable for years.
>
> **Priority tags:** **[P0]** required before the first public release / blocks merge · **[P1]** required for routine development · **[P2]** scheduled or release-level assurance.
>
> Precedence: Invariants > Rules > preference. The single biggest long-term risk to this project is **abandonment** (a solo, offline, open-source tool) — Part VIII exists because of that.

## Contents
- Part I — Product Invariants (INV-1…9)
- Part II — Architecture (the shape that stays changeable)
- Part III — Clean code & craft
- Part IV — Runtime, processes & data
- Part V — Security & privacy
- Part VI — Testing
- Part VII — CI/CD, tooling, packaging & release
- Part VIII — Human discipline (what tools can't enforce)
- Part IX — The 5 mistakes that would rot this project
- Part X — Directory layout
- Part XI — What to set up FIRST

---

## Part I — Product Invariants

These are why the project exists. Each has a mechanical guard where possible (Part VII).

- **INV-1 — Nothing leaves the device.** No core code path opens an outbound connection. No telemetry/analytics/crash-reporting/auto-update ping/remote CDN/font/script. All assets bundled. Server binds `127.0.0.1` only. *Guarded by a blocking test that monkeypatches sockets to raise (R-CI-2).*
- **INV-2 — The model never emits a score.** The model returns per-requirement verdicts + evidence anchors only. Every number the user sees is computed by a pure, tested function from stored verdicts + human-approved weights. No prompt anywhere asks for a number/%/rating. *Guarded by a grep gate (R-CI-3).*
- **INV-3 — Evidence is anchored & validated, never trusted.** The model may only cite application-generated **block IDs**; code validates each exists; a `supported`/`partial` verdict with a missing/invalid anchor is downgraded to `unassessable` + review. The UI re-fetches quote text from the anchored block; it is always labelled the **applicant's claim**, not verified fact.
- **INV-4 — Fail closed. Never a silent number.** Weak extraction, low confidence, invalid/truncated model output, or a broken anchor → **review state**. Never silently emit a score, a zero, or a default. `unassessable` is never treated as 0. No `except: pass`, no `… or default_score`.
- **INV-5 — No automatic rejection. Ever.** No code path rejects/filters/hides/deletes/auto-emails a candidate by score. The "will not build" list is enforced by *absence*: no headless batch-reject, no "export only the rejected", no auto-reply rejections. Sorting is allowed; taking an action on the tail is the human's, outside the tool.
- **INV-6 — Determinism & provenance.** Inference: `temperature=0`, fixed seed, pinned thread/batch config. Every scorecard stores model SHA-256, quant, llama.cpp build, prompt version, rubric version, extractor version, input hash. Compare/rank only across matching provenance. Claims read "reproducible under the recorded configuration", never "identical forever".
- **INV-7 — All document content is untrusted data, not instructions.** CV/JD text is DATA, never in an instruction position. Strip hidden/invisible text at extraction (white-on-white, off-page, sub-threshold, zero-width & bidi controls). Escape source before any prompt/grammar. A per-document grammar permits only real block IDs and verdict enums. Instruction-like content is flagged for review, not silently deleted.
- **INV-8 — Scoring runs only against a human-approved rubric.** A JD becomes a rubric only after a human confirms the normalized, versioned requirement set (mandatory vs preferred, weights, AND/OR, min-duration). Generated JD prose never auto-becomes a rubric. Weights live in versioned config the customer can edit — never magic literals.
- **INV-9 — Treat every file as hostile input.** Parsers run with hard limits (size, pages, timeout) and assume malice. Parameterized SQL only. Never `eval`/`exec`/`pickle`/`yaml.load`/unsafe deserialization on document-derived data. No secret in code or repo.

---

## Part II — Architecture: ports & adapters, functional core / imperative shell

The one architecture choice: **Hexagonal (ports & adapters)** — because in an offline app you can't hotfix, and everything that will change over the years is *external* (the model, the parsers, OCR, the DB, report formats, Windows APIs). Quarantine that volatility in adapters; keep the evidence/coverage logic pure.

- **R-ARCH-1 [P0] — Dependency direction is executable, not remembered.** `domain` imports only stdlib + domain. `application` imports `domain` + its own port definitions. Adapters import inward; the core never imports an adapter. FastAPI, Pydantic, SQLite rows, parser objects, llama.cpp JSON/handles **never** enter the domain. Enforce with `import-linter` in CI.
- **R-ARCH-2 [P0] — One narrow, consumer-owned port per replaceable capability** (3–6 methods): `DocumentParser`, `InferenceBackend`, `TextExtractor/OCR`, `ScorecardRepository`, `RubricStore`, `ReportExporter`, plus `Clock`, `IdGenerator`, `FileStore` for determinism. Ports accept/return canonical typed objects, never `dict[str, Any]`; never expose library-specific exceptions; use typed error categories (`UnsupportedFormat`, `ResourceLimitExceeded`, `BackendUnavailable`, `BackendTimeout`, `InvalidBackendResponse`, `Cancelled`). *The `Clock`/`IdGenerator`/`FileStore` determinism ports specifically are a DELIBERATE, documented deviation — not built (YAGNI, R-CODE-9, zero current need). The scoring core is already deterministic without them: fixed `seed=0` and `temperature=0` (INV-6, `application/use_cases/score_cv.py` + `adapters/outbound/inference/llamacpp.py`) over fixed rubric-order iteration. All wall-clock/random reads sit at the imperative shell: the scorecard row id (`uuid4`) + `created_at` (`adapters/outbound/persistence/sqlite_repo.py`) and the rubric `created_at` (`adapters/outbound/persistence/sqlite_rubric_store.py`) at the SQLite edge; the per-launch session credential (`secrets`, R-SEC-1) + per-request id (`uuid4`) at the HTTP edge (`adapters/inbound/http/app.py`, `middleware.py`); the ephemeral job id (`uuid4`) + the request/CV/job `duration_ms` log fields (`middleware.py`, `application/use_cases/analyze_and_store.py`, `application/use_cases/batch_runner.py`); and the WAL-conversion + health-check timeout deadlines (`time.monotonic`, `adapters/outbound/persistence/connection.py`, `bootstrap/model_server.py`) — all provenance/observability/security metadata, never a scoring input, so no verdict, coverage %, or cross-run comparison depends on them (INV-6 intact). These seams arrive with the first consumer whose OUTPUT depends on them (R-CODE-9).*
- **R-ARCH-3 [P0] — One composition root wires everything.** `bootstrap/` reads config, selects adapters, injects them. Nothing else constructs an adapter. No global mutable service singletons; no I/O at import time.
- **R-ARCH-4 [P0] — A shared contract-test suite per port** that every adapter must pass. If you can't write a fake + contract test for a port, it isn't a real seam. Adding an implementation = adapter module + registry registration + contract/integration tests + config/docs; **zero** edits to domain or existing adapters.
- **R-ARCH-5 [P0] — Static adapter registries, not scattered `if/elif`.** Parser registry keyed by MIME, exporter by format ID, OCR by strategy. **No premature plugin framework**: do not load arbitrary Python paths from config; a versioned plugin API comes only after a real external ecosystem exists.
- **R-ARCH-6 [P0] — Use-cases express operations, not CRUD.** `ImportCv`, `CreateOrReviseRubric`, `RunScreening`, `CancelScreening`, `GetReport`, `ExportReport`, `DeleteCandidateData`. Each owns its transaction boundary, port calls, state transitions, and error mapping. FastAPI endpoints validate input → invoke one use-case → map the result. **No business logic or SQL in endpoints.**
- **R-ARCH-7 [P0] — The pipeline is explicit, named, linear, with typed DTOs:** `ingest → extract → segment(blocks) → anchor → score → aggregate → persist → export`. Each stage is a pure function or one thin adapter call over a versioned dataclass. A new stage (e.g. an injection-scrub pass) inserts without spelunking.
- **R-ARCH-8 [P0] — Reference everything by stable IDs, never by position.** Block IDs, requirement IDs, rubric IDs, criterion IDs — never line numbers or list indices. (Generalizes the block-ID anti-injection decision codebase-wide.)
- **R-ARCH-9 [P1] — Version every durable or externally-consumed shape independently:** HTTP API (`/api/v1`), SQLite schema (migration revision), config (`config_version`), stored JSON (`schema_version`), export formats, adapter protocols. Generate the TypeScript API client from OpenAPI; fail CI on a diff. Never hand-maintain duplicate request/response types. *The HTTP-API specifics — the `/api/v1` URL prefix and the OpenAPI→TypeScript codegen — are resolved by ADR-0018: the client is build-free vanilla ES modules bundled and served in lockstep by the same process (no independently-deployed consumer that could skew a version), OpenAPI is deliberately off (`adapters/inbound/http/app.py`, `openapi_url=None`, R-SEC-1), and the Py↔JS routes + request/response DTO field names are pinned in CI by `tests/api/test_js_contract.py` (+ `test_frontend_contract.py`) instead of a codegen diff — that is the no-build-friendly guard replacing "OpenAPI-client-is-current". `/api/v1` URL versioning is deferred until a SECOND, non-bundled client exists (the flip trigger). The rest of the rule — SQLite migration revisions, stored-JSON `schema_version`, config/export/adapter versions — keeps full force and is implemented.*
- **R-ARCH-10 [P1] — Frozen public interfaces.** Released ports and the extension API change through deprecation (keep the old shape one release), never a silent signature change.
- **R-ARCH-11 [P1] — Rubrics, prompts, and scorecard schemas are versioned DATA assets** in `resources/`, loaded through a port — not code. This is what lets a new job-type rubric pack ship without a code release. *Prompt assets specifically: resolved by ADR-0029 — code-coupled packaged constants, deliberately no port until a second prompt pack exists.*
- **R-ARCH-12 [P0] — Design for evolution (open/closed).** *Open to extension, closed to modification of the core.* Every capability that could plausibly change lives behind a narrow port + registry so a new one is **added, never edited in**. **Single-device, CPU-only, and single-model are deployment/config choices — never architectural assumptions:** no single-"current-user" global state (keep an explicit actor/session seam even with one user); storage is owner/session-keyed from the first migration; the job runner and DB access are concurrency-safe from the start. Do **not** pre-build the future (no speculative multi-user code) — but the **seam exists from day one**, so GPU, a new model, a new format, or multi-device is an adapter/config change, not a rewrite. Anticipated axes → their seams: **ADR-0011**.

---

## Part III — Clean code & craft

- **R-CODE-1 [P0] — I/O at the edges, pure core.** Domain logic receives already-loaded data and returns plain values; it never calls llama.cpp, opens a file, or touches the DB. This is what makes the eval gate deterministic and tests fast.
- **R-CODE-2 [P0] — Domain types, not dicts/strings.** `NewType("BlockId", str)`, `class Verdict(Enum)`, `@dataclass(frozen=True)`. No `dict[str, Any]` across a module boundary. Make illegal states unrepresentable; validate once at the boundary ("parse, don't validate"), trust inward. Prefer enums/tagged unions over boolean combinations (`failed=True, partial=True`).
- **R-CODE-3 [P0] — One error strategy per layer; never swallow.** Domain returns explicit `Ok/Err` (or typed result) for expected failures; infrastructure raises. Every `except` catches a **specific** type, logs with context (CV id + stage + reason), and recovers or re-raises. Broad `except Exception` only at a process/request boundary. This directly protects INV-4. *In practice the domain raises typed `GhirbalError` subclasses (the "typed result" branch above) — there is deliberately no `Ok/Err` `Result` type in the repo — and the HTTP boundary maps them (`adapters/inbound/http`). Do not introduce a `Result` type mid-codebase (H-2); the specific-catch + boundary-mapping half of this rule keeps full force.*
- **R-CODE-4 [P0] — Inject collaborators** (LLM client, DB, clock, seed, ID generator) as arguments — never import-and-instantiate inside a function. This is what makes determinism (INV-6) and fast tests possible. *The LLM client, DB, and seed ARE injected today (`backend`/`repo` are `score_cv`/use-case arguments; `seed=0` rides `InferenceRequest`); the `clock` and `ID generator` are the deliberate exception — see R-ARCH-2's note. No scoring OUTPUT depends on wall-clock or a generated id, so those two seams are deferred until a consumer needs them (R-CODE-9), not injected pre-emptively.*
- **R-CODE-5 [P1] — Functions ≤ ~30 lines, one level of abstraction, ≤ 4 params** (else a params dataclass), nesting ≤ 3, cyclomatic complexity ≤ ~10 (Ruff `C90`). A function either *orchestrates* (calls named steps) or *does work* — never both. The 400-line file cap is meaningless if it's four 100-line functions. *(The tooling and CI cite this ≤400-line-per-file cap as **`CON-SIZE`**; its guard is `scripts/check_file_length.py`, gated in CI by R-CI-3(b).)*
- **R-CODE-6 [P1] — Name by intent & domain language.** `shortlisted_candidates`, not `res`/`lst`/`data2`. Booleans read as predicates (`is_scanned`, `needs_review`). No abbreviations; no single letters except loop indices.
- **R-CODE-7 [P1] — Comments explain *why*, never *what*.** Delete restate-the-code comments and commented-out code the moment you see them (AI assistants over-produce them).
- **R-CODE-8 [P1] — Guard clauses & early returns.** Forbid `else` after `return`. Handle exits first; let the happy path run unindented.
- **R-CODE-9 [P1] — Rule of Three.** Duplicate until it genuinely hurts a third time before abstracting. Never unify across bounded contexts just because two blocks rhyme (don't merge `parse_pdf` and `parse_docx`). A wrong abstraction costs 10× a duplication.
- **R-CODE-10 [P1] — No `# type: ignore` without a rule code + justification. No permanent feature flag** (each needs a removal issue + target release).

### Banned smells — review-blocking, each with its fix
| Smell | Fix |
|---|---|
| `dict[str, Any]` across a boundary | Dataclass / value object |
| Boolean/flag param selecting behavior (`score(cv, fast=True)`) | Two named functions |
| Primitive obsession (`str` block id, `int` score) | `NewType` / value object |
| Long parameter list (>4) | Params dataclass |
| Feature envy (fn mostly uses another object's data) | Move it there |
| Mutable default arg (`def f(x=[])`) | `None` + assign inside |
| Stringly-typed status (`if status == "ok"`) | `Enum` |
| God module / `utils.py` / `helpers.py` / `manager.py` / `services.py` | Split by cohesion; these names are banned |
| Scattered `if model == …` / `if file_type == …` | Adapter registry (R-ARCH-5) |
| Deep nesting / arrow code | Guard clauses (R-CODE-8) |
| Pydantic/ORM row/parser object as the internal model | Map to a domain type at the boundary |

---

## Part IV — Runtime, processes & data

- **R-RUN-1 [P0] — Long operations are persisted, bounded, cancellable job state machines:** `queued → preparing → running → validating → completed | failed | cancelled`. Persist transitions + timestamps; bounded local queue; recover jobs stuck in transient states after a crash; write final results atomically only after validation; operation IDs make retries idempotent. **No Celery/broker** — a bounded in-process runner suffices. Never block FastAPI's event loop on parsing/SQLite/subprocess. *[DEBT] The shipped batch runner (`application/use_cases/batch_runner.py`) meets `bounded` (≤8 running, ≤64 tracked jobs) and never blocks the event loop (daemon threads), but is an in-memory, 3-state tracker (`running → done | failed`), not the full persisted/cancellable machine — so this [P0] is NOT satisfied. Two gaps are DELIBERATE, recorded deferrals for a single-user local tool: durable/crash-recoverable transitions and the persisted queue (ADR-0016, ADR-0017 — "no durable jobs (R-CODE-9)", echoed in the runner docstring). Two gaps are genuine UNMET debt under active work, NOT waived: a cancel path (`CancelScreening` is a named R-ARCH-6 use-case but has no route in `app.py`) and idempotency (`POST /batch` takes only `rubric_version` + `cvs` — no operation key, so a double-submit re-scores the whole batch and appends duplicate scorecards). Do not read this rule as resolved; the cancel + idempotency slice is tracked debt.*
- **R-RUN-2 [P0] — All llama-server knowledge lives behind ONE supervisor** (only the inference adapter knows its path/flags/port/protocol). It provides: readiness/health checks; startup/request/idle timeouts; bounded stdout/stderr capture; cancellation; **process-tree termination via a Windows Job Object**; recovery from unexpected exit; a random loopback port; resource preflight (RAM/disk/context); stable error mapping. Launch via an **argument array**, never `shell=True` or a constructed command string.
- **R-DATA-1 [P0] — Database migration is a product feature.** Ordered, checksummed, **forward-only** SQL migrations run on DB open (or Alembic if you adopt SQLAlchemy — never add an ORM just for migrations; never `create_all()` as an upgrade). The app **refuses to open a newer incompatible schema**. Before migrating: consistent backup via SQLite's backup API (not a file copy of an open DB), integrity check, disk-space check. Apply transactionally; never auto-destroy data; test upgrades from every released schema.
- **R-DATA-2 [P0] — Scorecards are immutable, append-only, schema-versioned rows.** Re-analysis inserts a new row; readers dispatch on the stored version. Last year's scorecards keep last year's shape and still open. Provenance (INV-6) is a first-class value object stamped on every model/rubric-touched artifact.
- **R-DATA-3 [P1] — SQLite operational defaults:** `foreign_keys=ON` per connection, explicit `busy_timeout`, documented WAL/synchronous policy, short serialized writes, constraints + indexes for invariants/queries, no network filesystem.
- **R-CFG-1 [P0] — Config is typed, layered, versioned, inspectable.** One settings model (`pydantic-settings`) at the edge. Precedence: `built-in defaults < versioned config file < GHIRBAL_* env < CLI`. Reject unknown keys (or loud migration error); validate paths/ports/limits/adapter IDs at startup; store user data under `%APPDATA%`, never beside the .exe; record effective non-sensitive config with each run; centralize defaults (never repeated in UI/API/adapters). *Precedence at HEAD is `built-in defaults < GHIRBAL_* env` only, as `bootstrap/settings.py`'s docstring honestly states — the `versioned config file` and `CLI` layers are a pre-packaging target, not yet built (a config file is only useful once the app ships as a packaged `.exe`). What IS enforced now matches the rest of this rule: the single `pydantic-settings` model at the edge, loud rejection of unknown `GHIRBAL_*` keys (`_reject_unknown_ghirbal_env`), startup validation of paths/ports/limits, and user data under the OS app-data dir (never beside the executable). The layering is additive — a config-file source slots beneath env without touching call sites.*

---

## Part V — Security & privacy

- **R-SEC-1 [P0] — Localhost is a real attack surface** ("local" ≠ "trusted"; a malicious web page can call it). Bind loopback only; validate `Host` and `Origin`; disable permissive CORS; **per-launch random session credential** required on APIs + WebSockets (never logged); CSRF protection on state-changing requests; strict CSP + `frame-ancestors 'none'` + no-MIME-sniff; render CV/model text as **text, never raw HTML** (sanitize Markdown with a strict allowlist if used); never accept a server-side filesystem path from the browser; disable dev endpoints/stack traces in packaged builds; define upload/body/concurrency limits. WebView/UI calls sidecars only through the backend.
- **R-PII-1 [P0] — Specify the full PII lifecycle.** CV content can appear in: DB, WAL, backups, temp parser files, previews, exports, logs, crash reports, fixtures. Rules: logs carry IDs/durations/error-codes, **never** CV/rubric/model content; restrictive file permissions + private temp dirs; clean abandoned temp files on startup; deletion covers derived artifacts + backups per a documented retention policy; **don't claim secure erasure** on SSD/journaling FS — rely on OS account protection / full-disk encryption; **invent no custom cryptography**; diagnostic bundles need explicit user action, show contents, and are redacted by default.
- **R-SEC-2 [P1] — Publish & enforce resource/compatibility budgets:** max file size / page count / extracted-text size, parser duration/memory, model context/gen-length/RAM/disk, queue length, DB/log growth, supported Windows versions + CPU baseline (AVX policy), supported GGUF/llama.cpp combos, supported browsers. Exceeding a limit → a stable actionable error, never a hang/crash.
- **R-I18N-1 [P1] — Arabic, bidi & accessibility are architectural.** All UI copy in localization resources from day one; test both LTR/RTL; logical CSS properties (no left/right assumptions); isolate untrusted bidi text (`<bdi>`/plaintext); keep original text separate from search-normalized text; bundle fonts locally + verify Arabic glyph coverage; accessible roles, keyboard nav, focus management, contrast; test Unicode/Arabic/space/long Windows paths.
- **R-OBS-1 [P1] — Local observability, not telemetry.** Bounded rotating structured logs with run/job correlation IDs, component/adapter versions, state transitions, durations, stable error codes — no content/secrets. Provide an explicit redacted diagnostic-export. Never add telemetry to compensate for weak local diagnostics.

---

## Part VI — Testing

Use the pyramid as a **latency budget**, not a percentage quota.

| Layer | Tests |
|---|---|
| Pure unit | Domain rules, value objects, state transitions, normalization, application decisions |
| Port contract | The same behavioral suite against every parser / inference backend / exporter / repository |
| Integration | Real SQLite, real filesystem, real PDF/DOCX libs, subprocess protocol, migrations |
| API/UI | Py↔JS contract (`test_js_contract.py`/`test_frontend_contract.py`, ADR-0018), validation, accessibility, workflows (deterministic inference adapter) |
| Packaged E2E | The **frozen Windows app** — installer, launcher, persistence, process shutdown |
| Scheduled | Real pinned model, large corpus, fuzzing, mutation tests, performance regression |

- **R-TEST-1 [P0] — Mock only interfaces Ghirbal owns.** Never mock SQLite, FastAPI internals, parser libs, or Pydantic — exercise the real dependency. Test the subprocess wrapper with a tiny controllable **fake executable** (crashes, malformed output, delays, cancellation); also smoke-test the real pinned llama-server + a tiny licensed model.
- **R-TEST-2 [P0] — Deterministic & fast.** Per-test DB + temp dir; injected clock/seed/IDs; fixed seeds printed on failure; no sleeps/network/wall-clock/ambient-locale/order dependence. In UI tests wait for observable state. **No auto-retry on a gating test** — a retry launders the nondeterminism the gate exists to catch. A flaky test is fixed or quarantined (tracked) the same day.
- **R-TEST-3 [P1] — Fixtures are synthetic, licensed, PII-free, with documented provenance.** Never real personal CVs in the repo. Use Hypothesis for Unicode/path/state-machine/serialization properties; fuzz hostile parsing on scheduled CI; add concurrency tests (cancellation, duplicate requests, restart, SQLite contention).
- **R-TEST-4 [P1] — Gates:** ≥90% branch coverage for domain/application (the single machine-enforced gate is `fail_under` in `pyproject.toml`, pinned at that 90 floor so config ↔ this rule ↔ STATE name ONE number — measured 2026-07-24 ≈ 98%, F026/F027/F028), ≥90% changed-line coverage (exclusions justified); `mutmut` periodically on critical decision/state/migration modules — surviving meaningful mutants become tests. Performance thresholds on controlled hardware only.
- **R-TEST-5 [P0] — The golden-set eval gate** (INV-2/6): a versioned, human-labelled, bilingual (AR/EN) CV+JD fixture set. Any prompt/rubric/model/extractor/scoring change runs it; a regression **blocks merge**. Metrics: verdict precision/recall, evidence-anchor validity, false-`supported` rate, unassessable rate by language/doc-type, injection success, latency, memory.

---

## Part VII — CI/CD, tooling, packaging & release

### Toolchain (one tool per responsibility; config in-repo)
| Concern | Tool |
|---|---|
| Python env/lock | `uv`, committed `uv.lock`, frozen installs |
| Format/imports | Ruff formatter (drop Black/isort) |
| Lint | Ruff (`E,F,I,B,UP,S,SIM,PERF,PL,C90,BLE`) — its `S` rules cover Bandit |
| Types | Pyright strict (Python); no frontend TS — vanilla ES modules, no `tsc` (ADR-0018) |
| Architecture | `import-linter` |
| Tests | `pytest`, `pytest-cov`, Hypothesis; `node --test` for JS (zero-dep, ADR-0018 — no Vitest/Testing Library/Playwright) |
| Secret scan | Gitleaks |
| SAST | Semgrep on PRs; CodeQL on schedule/release |
| Dep vulns | `pip-audit` (Python) + OSV-Scanner (lockfiles); Grype on the staged release |
| Licensing | REUSE + an explicit dependency/model license allowlist (AGPL-clean) |
| SBOM | CycloneDX (Python/Node) + Syft (final artifact) |
| CI security | `actionlint` + `zizmor`; pin every Action by full commit SHA |
| Frontend deps | none — no-build vanilla ES modules; no `pnpm`/`pnpm-lock.yaml`/shipped `node_modules` (ADR-0018) |
| Commits / release | `commitlint`, `release-please`, Renovate |
| Packaging | PyInstaller (**one-dir**) + Inno Setup/WiX installer; PSScriptAnalyzer for PS scripts |

**Toolchain reconciliation (wired today vs. target).** *The front-end rows are resolved by ADR-0018: the UI is build-free vanilla ES modules tested with `node --test`, so there is deliberately no `tsc`/Vitest/Testing Library/Playwright/`pnpm`/`pnpm-lock.yaml`/`node_modules` — this is superseded, not deferred. The gate wired at HEAD is `.github/workflows/ci.yml`: Ruff (lint + format), Pyright, `import-linter` + `check_core_purity`, the custom INV/CON guard scripts (`check_file_length`, `check_no_score_prompts`, `check_no_cv_in_logs`), `pytest --cov`, and `node --test`. A minimal supply-chain slice is now wired as an **advisory** (`continue-on-error`, non-blocking) `security` job in `ci.yml` — **Gitleaks** (secret scan) + **`pip-audit`** over the locked deps (F039); advisory so a freshly-disclosed CVE can't red a green product before hardening, and it flips to blocking at the first public release (R-CI-8 exception scope). The remaining rows — Semgrep/CodeQL, OSV/Grype, REUSE + license allowlist, CycloneDX/Syft SBOM, `actionlint`/`zizmor`, `commitlint`/`release-please`/Renovate, PyInstaller + installer/PSScriptAnalyzer — are pre-release targets, NOT yet wired; they gate before the first public release ([P0]/[P2] as tagged), not routine development.*

- **R-CI-1 [P0] — One command builds everything; CI runs that same command.** If it can't run on your laptop, you debug CI blind.
- **R-CI-2 [P0] — The offline guard is a blocking test** (INV-1): a fixture monkeypatches sockets/`httpx`/`urllib` to raise; the suite runs under it. It must be mechanically impossible to merge a network call.
- **R-CI-3 [P0] — Custom invariant gates** (no off-the-shelf tool covers these): (a) no-score/percentage grep over the prompts dir incl. Arabic `نسبة`/`تقييم`/`رتّب` (INV-2), (b) 400-line file cap script, (c) determinism test (same input → identical output), (d) model + llama.cpp SHA-256 verify against `artifacts.lock` (currently the `MANIFEST`/`NLI_MANIFEST` in `scripts/setup_model.py`, ADR-0021; graduates to `artifacts.lock.toml` at packaging — see Part X).
- **R-CI-4 [P0] — Lockfiles committed; CI installs with `uv sync --locked`** (Python — `uv.lock`; the "+ frontend" lockfile is N/A, the UI ships zero JS deps per ADR-0018). A drifting lockfile fails the build. *`--locked` verifies the lock is up-to-date with `pyproject.toml` and then installs it; `--frozen` installs the lock WITHOUT checking freshness (uv's docs), so it would silently accept a `pyproject.toml` edit that was never re-locked — `--locked` is the flag that actually delivers "a drifting lockfile fails the build" (F022).*
- **R-CI-5 [P0] — `main` is always releasable.** Trunk-based: protected `main`, short-lived branches, **PR even when solo** (retains CI + decision history), required status checks (no artificial second-review), squash-merge, signed release tags, no permanent `develop`. *There is no GitHub remote yet, so `ci.yml` cannot run and branch protection cannot be set (adding the remote is a founder action outside this repo). Until then enforcement is the local git-hook gate — `pre-commit` (commit + pre-push) mirroring `ci.yml` — per **ADR-0030** (F007); `ci.yml` is written and will run on first push.*
- **R-CI-6 [P0] — Test the packaged artifact, not the source.** A `packaged-smoke` job runs the frozen app on a **clean, non-admin Windows account with networking disabled**: launch, import, process a sample, restart, migrate, export, shut down; verify only loopback ports open and **no orphan child process** remains; test spaces/Arabic/long paths.
- **R-CI-7 [P1] — Pre-commit is fast** (Ruff lint+format, TOML/YAML/JSON syntax, merge-conflict/large-file/private-key checks, Gitleaks, commitlint). Full Pyright + architecture + unit + `node --test` (JS) run at pre-push and CI. CI repeats every hook — local hooks are convenience, not enforcement, EXCEPT while there is no remote: until one exists the same hooks are the only mechanical gate (R-CI-5, ADR-0030), so the pre-push stage in `.pre-commit-config.yaml` deliberately mirrors the full `ci.yml` gate. *`Prettier` and the `TS run` step are dropped as superseded by ADR-0018: the no-build vanilla-JS UI ships no TypeScript and no front-end formatter, so its guard is `node --test` + the Py↔JS contract tests, not `tsc`/Prettier. The remaining Python hooks (Ruff, Pyright, import-linter) keep full force per the toolchain-reconciliation note above. The commit-stage secret guard is `detect-private-key` (offline); the fuller **Gitleaks** scan needs a network-fetched binary so it runs in `ci.yml`, not the offline pre-commit set (F039); `commitlint` stays a pre-release target.*
- **R-CI-8 [P1] — Security & license gates block** on high-severity findings: Gitleaks, Semgrep, `pip-audit`/OSV, and a REUSE/allowlist license check (AGPL-clean). Exceptions need a checked-in reason + scope + **expiry date**.

### Sample CI pipeline (GitHub Actions — all block merge)
`policy` (Conventional-Commit title, changelog/generated-file check, actionlint) → `locks-and-inputs` (frozen resolve, `artifacts.lock` hash/size/license verify, `deptry`) → `static-backend` (Ruff, Pyright, import-linter) → `static-ui` (Prettier/ESLint/tsc, OpenAPI-client-is-current) → `unit` (+ coverage gates) → `contracts-integration` (all port contract suites, real SQLite/parser/FS, migration tests, subprocess crash/timeout/cancel) → `api-ui-e2e` (real server + deterministic adapter, Playwright AR+EN, localhost-auth/origin tests) → `behavior-eval` (determinism + golden gates; a model/parser/prompt change triggers the larger set) → `security-license` → `windows-build` (build UI, freeze with checked-in PyInstaller spec, stage llama.cpp/migrations/assets/licenses) → `packaged-smoke` (R-CI-6). **Nightly:** vuln-DB scan, CodeQL, parser fuzzing, mutation tests, full real-model eval, perf/memory regression, clean-VM install matrix.

*This is the TARGET release pipeline, not the wired one (see the toolchain reconciliation note above; wired = `.github/workflows/ci.yml`). The `static-ui` stage's `OpenAPI-client-is-current` check is superseded by ADR-0018 — the Py↔JS contract tests (`test_js_contract.py`, `test_frontend_contract.py`) are the guard, and there is no Prettier/ESLint/`tsc` step for a no-build UI. The security/packaging/eval stages are pre-release targets.*

### Packaging & release
- **R-PKG-1 [P0] — Reproducible offline build.** PyInstaller **one-dir** (one-file self-extracts to temp → AV/startup/subprocess pain). Installer (`.exe`) via Inno Setup/WiX. Pin exact Python minor + `uv`/Node/`pnpm`/PyInstaller/installer/frontend tooling. Build a hash-verified wheelhouse + frontend store for offline reconstruction. Keep `artifacts.lock.toml` for llama.cpp / model packs / native DLLs (SHA-256 + size + upstream rev + license + compatibility). **Never download executables or models at runtime.** Build the UI before freezing. *Front-end tooling here is superseded by ADR-0018, not deferred: `pnpm` and the offline `frontend store` do not exist — the UI ships zero JS deps as no-build vanilla ES modules, so there is no bundler/`pnpm` store to reconstruct (the `pnpm-lock.yaml` in the Part X tree is the same reconciled entry). `Node` stays pinned only as the `node --test` runtime (dev-only), not a build tool. `Build the UI before freezing` collapses to staging the static ES modules already served from `src/ghirbal/adapters/inbound/http/static/` — there is no build step. The rest keeps full [P0] force as genuine pre-release targets: PyInstaller one-dir + Inno Setup/WiX installer, the pinned exact Python minor + `uv`, the hash-verified Python wheelhouse, and `artifacts.lock.toml` for the llama.cpp/model/DLL pins.*
- **R-PKG-2 [P0] — Release-tag pipeline:** verify tag `vMAJOR.MINOR.PATCH` signed on protected `main` → recreate locked inputs → build payload once → run the full suite against **that exact payload** → generate SBOM + third-party notices + checksums → build provenance/attestation → Authenticode-sign (optionally Sigstore) → verify signatures/hashes → publish installer + checksums + SBOM + notices + changelog + **the corresponding AGPL source/build scripts**. **Never rebuild or replace a published version.**
- **R-PKG-3 [P1] — No silent auto-update** of an offline product; support an explicit **signed offline update package**. Preserve user data across upgrade/uninstall (installation files and user data fully separate).
- **R-VER-1 [P1] — Versioning:** SemVer for the app; Conventional Commits with scopes (`parser`,`db`,`inference`,`ui`,`packaging`) and `!` for breaking; `release-please` drives version + `CHANGELOG.md`; derive version from the tag (not hand-maintained). DB/config/export schemas keep their **own** versions ≠ app version.
- **R-DEP-1 [P1] — Dependency updates via Renovate:** weekly grouped dev-tool patch/minor; **separate** PRs for runtime parsers / llama.cpp / models / PyInstaller / DB libs; immediate security PRs; **no auto-merge of runtime deps**. Every dep PR: regenerate lock+hashes, review upstream changelog + license, run full + packaged-smoke + (if parsing/inference may change) golden, refresh wheelhouse/SBOM/notices. A cache is speed, never a source of truth.

---

## Part VIII — Human discipline (what tools can't enforce)

The #1 death of a solo open-source project is abandonment. These protect the rarest resource: *your willingness to open the repo again.*

- **H-1 — Write for one reader: you, tired, in six months.** Any file/function is understood top-to-bottom in one read without opening another file. If understanding one behavior needs three files, the design is wrong.
- **H-2 — The existing code is the style guide — and the real prompt.** Before writing anything new, find the nearest sibling and copy it exactly (naming, error shape, structure); tell the AI "do it like we did there". AI mirrors what it sees — the first tolerated inconsistency is the seed of sprawl.
- **H-3 — Never merge a line you can't explain aloud.** You're the editor, not the transcriber. The day un-understood code enters is the day the project becomes a burden.
- **H-4 — Every feature pays rent for life.** Before accepting one: "will I happily maintain this free in three years?" Hesitation = no. Keep a "what Ghirbal will never do" file and answer politely with it.
- **H-5 — Buy abstraction at the third repetition, never in anticipation.** (Mirror of R-CODE-9, as a habit.)
- **H-6 — "Why" is written at the moment of decision, beside the code, or it dies.** Non-obvious choices get a short note (comment or `docs/adr/`) with date, the rejected alternative, and why. Code holds "how", git holds "when"; only your head holds "why" — and it empties every few months.
- **H-7 — Size is a budget; deletion is an achievement.** Ceiling: the whole project reads in a day. Every big addition pays with a deletion/merge elsewhere.
- **H-8 — Treat a dependency like a marriage, not a handshake.** Add one only if it can outlive you in the project (llama.cpp yes; a 200-star lib no). 100 lines you own beat an import you don't understand — every dead dep is a broken "works in years" promise in your name.
- **H-9 — Run the "stranger's hour" with the cheapest stranger: a fresh, memory-less AI session** given only the README, asked for a small change. Where it gets lost, a human contributor gets lost — fix the docs, not the session.
- **H-10 — A project's life is its pulse, not its leaps.** A fixed small monthly ritual (delete dead code, bump a README line, cut a tiny release, answer an issue) beats the deferred big feature. Abandonment starts with one silent month.
- **H-11 — Cleanliness serves the next change; with no next change it's deferred luxury.** No refactor without a near behavioral reason. Boring working code that shipped beats elegant code still on the bench. Stop polishing when the smell table passes.

---

## Part IX — The 5 mistakes most likely to rot this project

| # | Mistake | Preventing rule |
|---|---|---|
| 1 | A `screening_service.py` that parses + prompts + scores + writes SQLite + formats responses | One use-case per operation; all external behavior through narrow ports (R-ARCH-1/2/6) |
| 2 | Repeated `if model == …` / `if file_type == …` / `if export_format == …` branches | Static adapter registries + capability selection + shared contract suite (R-ARCH-5/4) |
| 3 | Pydantic models / ORM rows / raw parser objects / llama JSON becoming the internal model | Canonical domain types with explicit mapping at every boundary (R-CODE-2) |
| 4 | Editing SQLite/config/storage in place, or dumping versionless JSON | Forward migrations + backups + constraints + independent schema versions (R-DATA-1/2) |
| 5 | Mock-heavy tests that pass while the frozen Windows app can't launch/migrate/stop llama-server | Real adapter integration + mandatory clean-machine packaged smoke test (R-TEST-1, R-CI-6) |

---

## Part X — Directory layout

```
ghirbal/
├─ pyproject.toml · uv.lock · pnpm-lock.yaml · artifacts.lock.toml
├─ src/ghirbal/
│  ├─ domain/            # PURE: stdlib only. models/ value_objects/ policies/ errors.py
│  ├─ application/       # use_cases/ ports/ dto/ errors.py  (imports domain only)
│  ├─ adapters/
│  │  ├─ inbound/http/                       # thin FastAPI
│  │  └─ outbound/ persistence/sqlite/ parsing/{pdf,docx}/ inference/llamacpp/ ocr/ exporting/ filesystem/
│  ├─ bootstrap/         # composition.py registry.py settings.py lifecycle.py  (the only wirer)
│  ├─ resources/         # versioned DATA: prompts/ rubrics/ schemas/
│  └─ __main__.py
├─ migrations/           # numbered, forward-only, checksummed
├─ ui/                   # src/ generated/ tests/  (all assets local, no CDN)
├─ tests/                # unit/ contract/ integration/ e2e/ migrations/ fixtures/synthetic_documents/
├─ evals/                # datasets/ expectations/ runners/   (golden-set gate)
├─ packaging/windows/    # pyinstaller/ installer/
├─ docs/                 # architecture.md compatibility.md data-lifecycle.md threat-model.md release-process.md adr/ DEBT.md
├─ third_party/          # notices/ licenses/
└─ .github/workflows/
```
No top-level `common`/`misc`/`shared`. Put a concept with the layer that owns it; extract only after two genuine consumers.

**Layout reconciliation (target diagram vs. HEAD).** This tree is the intended end-state; several entries diverge from HEAD by decision or are release-milestone targets — verify against the repo, not this diagram:
- `pnpm-lock.yaml` — will not exist; the UI ships zero JS deps (ADR-0018).
- `ui/` — the front-end lives at `src/ghirbal/adapters/inbound/http/static/` (an inbound adapter, ADR-0018), not a top-level `ui/`.
- `migrations/` — forward-only migrations are code in `src/ghirbal/adapters/outbound/persistence/migrations.py`, not a top-level SQL dir (R-DATA-1 is satisfied there).
- `evals/` — the golden-set gate lives at `tests/golden/` (fixtures + `test_metrics.py`).
- `artifacts.lock.toml` — not yet; the model/NLI SHA-256 + version pins live in `scripts/setup_model.py`'s `MANIFEST`/`NLI_MANIFEST`, which plays the `artifacts.lock` role until the packaging milestone.
- `packaging/windows/`, `third_party/`, `docs/DEBT.md` — release-milestone targets, not yet created (PyInstaller/installer, third-party notices, and a dedicated debt ledger are pre-release work; tracked debt currently lives inline as `[DEBT]` annotations, e.g. R-RUN-1).

---

## Part XI — What to set up FIRST (before feature code)

Consolidated from every reviewer's "top 5". Each, skipped, is paid for forever.

1. **Branch protection on `main` + a minimal green CI** (R-CI-1/5). Nothing else is enforceable until merges are gated.
2. **Make layer boundaries executable** — `import-linter` so domain/application never import FastAPI/SQLite/parser/llama.cpp (R-ARCH-1). This locks the whole architecture.
3. **The offline network guard as a blocking test** (R-CI-2, INV-1) — the product's core promise, mechanically enforced.
4. **The machine-checked style contract:** Ruff + Pyright strict + import-linter in CI + pre-commit (R-CODE, R-CI-7). The only rules that survive AI-assisted, multi-session work are the ones a machine enforces.
5. **One composition root + narrow ports + a contract-test suite per port** (R-ARCH-2/3/4). Day-one swappability.
6. **I/O at the edges, pure core + domain types** (R-CODE-1/2). The substrate that makes determinism, the eval gate, and refactoring possible.
7. **The three custom guard scripts + model SHA verify** (R-CI-3): 400-line cap, no-score-in-prompt grep, determinism test.
8. **Forward-only migrations + immutable scorecards + the provenance object** (R-DATA-1/2). The hardest thing to retrofit; protects the customer's data across years.
9. **The golden-set eval gate**, wired early even with a tiny set (R-TEST-5). Your only defense against silent scoring regressions.
10. **Secure localhost + the packaged-artifact smoke test** (R-SEC-1, R-CI-6). Ship the real thing, safely — test the `.exe`, not the source.

---

*Ghirbal — يقرأ أولًا. القرار لك دائمًا.*
