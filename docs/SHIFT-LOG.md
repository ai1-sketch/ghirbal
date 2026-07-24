# Autonomous shift log — acting maintainer

The founder handed operational authority for a ~15-hour window (started 2026-07-14 evening) and is
unreachable. This log records every significant decision, its rationale, the alternatives weighed, and
the risks reviewed — so the founder can resume without gaps. Binding rules unchanged: `AGENTS.md` +
`CODING_STANDARDS.md`; read-first/evidence-based; red-team every decision; keep `main` releasable; the
whole gate must pass before any change; no new dependency (founder away → stdlib only, H-8).

## Standing decisions for the shift

- **Commit cadence:** clean single-concern commits to `main` (the established workflow this project uses;
  the founder reviews commits directly). No push to any remote, no PRs — nothing outward-facing without
  the founder (and the project is offline anyway). *Alternative:* a feature branch — rejected because the
  whole session has worked on `main` and the founder expects to review `main` commits.
- **Scope discipline:** do the explicitly-requested work first (red-team the last change; add logging),
  then only SAFE, high-value improvements. Anything that widens the security/attack surface while the
  founder is away needs an unusually high bar (see Binary upload below).
- **Every decision** goes through: read the real code → design (multi-perspective incl. Fable on
  architectural calls) → red-team → implement → full gate → document here.

## Plan (priority order)

1. **Red-team the last change** (front-end hardening, ADR-0018) — explicit ask. Fix confirmed findings.
2. **Comprehensive logging** (explicit deliverable) — design (workflow + Fable + design red-team) → ADR
   → implement → red-team. Stdlib only. Hard bars: INV-9 (never log CV content), INV-1 (local only),
   bounded growth (R-SEC-2), fail-closed events visible, no noise.
3. **Reassess** the whole picture, close safe gaps, keep quality rising, document here.

## Decision: defer binary CV upload (Phase 3.5) — do NOT ship it unsupervised

Phase 3's design (ADR-0017) deferred PDF/DOCX upload to its own slice with its own ADR + a HARD red-team
because it is the only slice that touches security-critical middleware AND opens an untrusted-binary
parser surface (zip-bomb DOCX, PDF resource exhaustion, base64/Content-Length budget interaction).
- **Decision:** I will NOT ship binary upload during this unsupervised window. I will, if time allows,
  produce the ADR + a design + a hard red-team analysis so it is *ready for the founder to approve*, but
  turning on an untrusted-binary attack surface with no one to catch a mistake is exactly the kind of
  irreversible-risk call that should wait for sign-off.
- **Rationale:** "leave no gaps" is weighed against "within the rules/principles" and "don't introduce a
  decision that violates the standards." The standards themselves gate this slice. Text CVs already
  deliver full current value.
- **Risk if wrong:** the founder wanted it done now → mitigated by having it fully designed + red-teamed
  and ready to enable.

## Timeline / entries

- **T0** — Oriented: working tree clean at `8ac476c`. Launched (a) the front-end-hardening red-team and
  (b) the logging-design workflow (map → proposals incl. Fable → adversarial synthesis) in parallel.
  Created this log.
- **T1 — Red-team of the last change (front-end hardening, ADR-0018): 2 raw, 0 confirmed. CLEAN.**
  4 lenses (security/correctness/privacy/simplicity) + adversarial verify. Security, correctness, and
  privacy found nothing. Two simplicity findings, both refuted and I re-checked and agree:
  (1) *"runtime `assertContract()` is redundant and fails into a silent dead UI"* — backwards: it
  **throws loudly** on drift (INV-4-compliant), only on drift CI already catches; runtime+CI is
  defense-in-depth. (2) *"the served `static/js/package.json` is a leak"* — inert `{"type":"module"}`,
  no secret, and required for `node --test` to parse the modules. No code change needed.
  *Considered, not actioned (YAGNI):* making `main.js` show a user-visible banner instead of a
  console-only throw on drift — it only triggers on a CI-caught dev error, so not worth the code.
- **T2 — Comprehensive logging designed, built, and gated (ADR-0020).** Design via a 3-perspective
  workflow (minimal / observability / **Fable**) + adversarial synthesis. **Fable's decisive insight:**
  the CV-content leak vector is NOT our own log statements but **exception text + third-party log
  bodies** — so the no-content guarantee (R-PII-1/R-OBS-1, mislabeled "INV-9" by the design; corrected)
  is **structural at the sink**: a `NamespaceFilter` (only `ghirbal.*`/`uvicorn.*`) + a `SafeFormatter`
  (strips exception messages, escapes control chars, caps length). Stdlib only (no dep, H-8), no port
  (R-CODE-9), domain silent, two local handlers (~20 MB rotating file + stderr, no network handler,
  INV-1). `cv_id`/`filename` are NEVER logged — server tokens (`request_id`/`job_id`+`cv_index`/
  `scorecard_id`) correlate instead. Built in 6 clean commits: core sink + settings + `__main__`;
  AST gate `scripts/check_no_cv_in_logs.py` (wired into the gate/CI); HTTP request logging +
  `application/correlation.py`; pipeline instrumentation; adapters + rubric audit. **The AST gate
  caught `result.text` reaching a log call and forced a precompute — it works.** **THE CANARY**
  (`test_logging_canary.py`): a sentinel planted in the CV body, filename, cv_id, and model output
  appears **zero** times in the real log file across analyze + batch + unparseable/injection/
  unreadable-pdf paths, while all events fire. Full gate green throughout. *Scope deferred (noted in
  the last commit):* per-parser extraction lines + a redacted diagnostic-export (an R-PII-1/R-OBS-1
  follow-up). Next: red-team the logging.
- **T3 — Red-team of the logging (4 lenses + adversarial verify): 8 raw, 1 confirmed LOW, fixed.**
  No content-leak, INV-1, or correctness defect survived (the structural sink, the AST gate, the
  contextvar resets, and `raiseExceptions=False` all held under attack). The one confirmed finding:
  the C0 escaper missed the Unicode line-separators (U+0085/U+2028/U+2029) and bidi override (U+202E)
  in the two attacker-influenced free-text fields (`route=` from `request.url.path`, `ext=` from an
  upload filename) — a **log-forgery/anti-forensics** gap (a Unicode-aware `splitlines()`/editor could
  be fooled), **not** a content leak. Fixed: those code points are now escaped, with a regression
  test. **197 tests, all gates green. Logging: DONE + red-teamed.**
- **T4 — Core-pipeline correctness review (4 readers + adversarial verify): 12 raw, 5 confirmed, all
  fixed.** A deep hunt over the older crown jewels (domain scoring, app scoring, parsing, persistence).
  **1 MEDIUM** (real design defect): `segment_blocks` split only on blank lines, so a PDF/plain-text CV
  with single-newline lines collapsed into ONE block per page — every requirement anchored to the same
  giant block, defeating evidence granularity (INV-3). The verifier reproduced it empirically against
  pdfium. Fixed to split on any newline run (blank-line inputs unchanged). **4 LOW**, all fail-closed
  hardening: dedup a repeated evidence block id; catch `DuplicateRequirementIds` → `CorruptRubric`;
  read scorecard evidence strictly (a tampered row fails closed, not silent-empty); reject a JSON bool
  as `coverage.percent`. Regression tests for all five. **204 tests, all gates green.**

- **T5 — Binary-upload design (Phase 3.5) → ADR-0019 (Proposed), + 3 latent bugs it surfaced, fixed.**
  Ran a design+red-team workflow (transport / security / simplicity) for PDF/DOCX upload. It produced a
  sign-off-ready design (base64-in-JSON, a flat 512 MB wire cap, a subprocess sandbox for the native
  parsers as the honest "never crash/hang" linchpin) — written up as **ADR-0019 (Proposed)** for the
  founder to approve; **I did NOT ship the binary surface**. As a bonus it found — and I fixed — 3 real
  latent gaps in shipped code: **PDF had no page cap** and **DOCX inflated the zip unbounded** (both
  INV-7 violations — "parsers assume malice"; now `ResourceLimitExceeded` → review row, with the DOCX
  guard doing a *capped streaming read* so a lying `ZipInfo.file_size` can't bypass); the third
  (Content-Length gate skips a chunked/absent header) is scoped into the binary slice. **211 tests.**

- **T6 — Founder APPROVED binary upload ("ممتاز الان رح تبدا رفع ملفات PDF/DOCX") → Phase 3.5 SHIPPED,
  browser-verified, twice red-teamed. ADR-0019 → Accepted.** With explicit sign-off the deferral in the
  decision above was lifted. Built in gated vertical slices (each tested + gated): **S1** DTO
  `content_b64` + exactly-one discriminator + decoded-byte budget; **S3** parser text ceilings + a
  pinned XXE/entity-non-resolution test; **S4** the honest linchpin — a one-shot `SubprocessDocumentParser`
  (`spawn` + `Pipe` + `poll(timeout)` + `terminate`) wrapping ONLY the native pdf/docx parsers, so a
  crafted file that hangs/segfaults their C code is a fail-closed review row, not a server crash; **S5**
  frontend upload path (`b64.js` + `node --test`, `batch.js` suffix branch, `index.html accept`).
  **Browser-verified end-to-end** against the real subprocess-sandboxed server: a real PDF uploaded via
  the UI → a roster row with `unreadable=0` (the subprocess parse produced text; must-have-gap band is
  just the Fake backend's empty output failing closed). **S6 hard red-team (6 lenses + adversarial
  default-refute verify): 4 confirmed, all fixed** — **D1 (HIGH)** non-ASCII `content_b64` / lone-surrogate
  `content` raised a plain `ValueError`/`UnicodeEncodeError` that escaped the `binascii.Error` handlers →
  `/batch` 500 dropped the whole batch, `/analyze` 500 (now normalized in `_cv_bytes`); **D4 (MED)**
  FastAPI's default 422 echoed the raw CV + 500-crashed on a surrogate → a custom handler returns loc+msg
  only (R-PII-1); **D3 (LOW-MED)** `MAX_BODY_BYTES` was header-only and the ADR/comments claimed a
  streaming guard that never existed → a real pure-ASGI `BodySizeLimitMiddleware` (docs made honest);
  **D2 (MED)** the DTO field caps 422'd the whole batch on one oversize CV → per-CV enforcement in
  `_cv_bytes`. **A re-red-team of those fixes (4 lenses): 2 more, both fixed** — **F6 (MED)** D2 was
  incomplete (cv_id/filename caps + xor still dropped the batch on a long-filename CV) → `BatchCvIn` is
  now a loose standalone model; **F5 (LOW)** the streaming 413 was mis-logged as `status=400` → the
  middleware stamps the real status in the ASGI scope. **A final focused adversarial pass on F5/F6 found
  ZERO new defects.** Commits: 6b44c69 (S5), 882bc4d (D1+D4), 0cd28f0 (D3), 8864af2 (D2), 47773f8
  (F5+F6). **234 Python + 16 JS tests, all gates green.** *One residual, flagged as a follow-up task
  (not shipped):* the frontend posts all files in ONE `/batch` and `cvs` is capped at 500, so >500 CVs
  422s the whole batch — client-side chunking is the fix.

- **T7 — Founder ruled on the two post-review observations; both handled.** (1) **>500-CV batch drop:**
  the founder confirmed it is a **frontend problem, not the binary slice**, and to **record it as a
  future task** — done (STATE.md "In progress", the ADR-0019 dispositions, and the spawned task
  `task_7ccd5d2a`); NOT implemented (client-side chunking is a separate frontend concern). (2)
  **413 lacked `X-Request-Id`:** implemented — `BodySizeLimitMiddleware` now reads the correlation
  contextvar request-logging mints and stamps `X-Request-Id` on the streaming 413, so it correlates
  to its access line (12-hex id, no CV content, R-PII-1). A test pins that the 413 carries a real
  minted id (proving the contextvar propagates through the nested BaseHTTPMiddleware). Commit 7ec6ad1.
  **235 Python + 16 JS tests, all gates green.**

- **T8 — Founder directed the >500-CV fix NOW as a HARD CAP (not chunking) + confirmed a memory
  concern; both shipped + red-teamed.** The founder ruled: the platform must **refuse** more than
  `MAX_BATCH_CVS` files (not split them), and asked me to confirm the memory behaviour. I confirmed
  the risk was real — `readFiles` used `Promise.all(map(readOne))`, firing a `FileReader` for every
  selected file at once (all bytes in memory together) — and fixed both (commit e97aa9a): (1) the cap
  is single-sourced (server injects it into the page; UI reads it, tested for no drift) and enforced
  BEFORE any read (immediate message on select + a hard `prepare()` gate); (2) files are read **one
  at a time** (`readFilesSequential`) — browser-measured max 2 concurrent reads across 12 files (the
  onload→loadend handoff) vs 12 before. Pure logic in `upload.js` (no DOM) is `node --test`-covered
  (cap allows 500 / refuses 501; reader strictly one-at-a-time). Browser-verified: 501 → refused
  before any read; 2 → normal flow scores both. **Red-team (3 lenses): 0 confirmed.** It surfaced one
  pre-existing rough edge — a full in-count batch over the 512MB body budget showed a generic error —
  fixed to a size-specific 413 message (commit 506af41). The earlier chunking follow-up task is
  **superseded** (the founder chose a hard cap). **237 Python + 20 JS tests, all gates green.**

## On your return — handoff

**State: `main` is releasable, the whole gate is green.** Everything below is committed to `main` in
clean single-concern commits with rule-ID citations; every decision is in this log or an ADR.

**What I did this shift (all red-teamed):**
1. Red-teamed the last change (front-end hardening, ADR-0018) — **clean, 0 confirmed**.
2. Built **project-wide PII-safe logging** (ADR-0020) — the big deliverable. Structural no-content
   guarantee, an AST gate + a canary proving it, local + bounded (INV-1/R-SEC-2), correlation ids.
   Red-teamed (1 LOW fixed).
3. A core-pipeline correctness review (T4) — findings + fixes recorded below.
4. **Shipped binary PDF/DOCX upload (Phase 3.5, ADR-0019 Accepted) after your approval** — base64
   transport, a subprocess sandbox for the native parsers, a streaming body cap; browser-verified
   end-to-end; **twice red-teamed (4 impl findings + 2 fix-of-fix findings, all fixed)**. Details in T6.
5. **Shipped a hard 500-file batch cap + memory-safe one-at-a-time reading** (T8) at your direction,
   after confirming the memory concern was real. Single-sourced cap, red-teamed (0 confirmed).

**Decisions you may want to revisit (rationale in-line above):**
- **Binary PDF/DOCX upload — SHIPPED per your approval** ("رح تبدا رفع ملفات PDF/DOCX").
  [ADR-0019](adr/0019-binary-cv-upload.md) is **Accepted**, with the full implementation + red-team
  outcome appended to it. The >500-CV case is now closed the way you directed (T8): a **hard 500-file
  cap** (the platform refuses more) + memory-safe one-at-a-time reading — not chunking.
- **Logging scope:** per-parser extraction lines and the **redacted diagnostic-export** (R-PII-1/
  R-OBS-1 asks for a user-triggered, redacted log-export) are consciously deferred follow-ups — small,
  safe, and additive whenever you want them.
- To read the logs: `%LOCALAPPDATA%\Ghirbal\logs\ghirbal.log` (logfmt; `GHIRBAL_LOG_LEVEL` to tune).

**Still founder-blocked (unchanged):** the GGUF model + the 3 validation gates; the golden-set eval;
the `llama-server` supervisor — all need the real model / labeled Gulf CVs / hardware.

**Next steps, in priority order:** (1) the redacted diagnostic-export (small); (2) a durable/resumable
batch runner (R-RUN-1 — currently in-memory, a known P0 gap, a bigger change). *(The >500-CV batch
issue is now closed by a hard cap — T8; chunking is no longer planned.)* Founder-blocked items
(model, golden-set eval, llama-server supervisor) still need the GGUF + real Gulf CVs.

## Post-shift correction — 2026-07-24 (branch `wave-5`, HEAD `ea514f2`)

_Append-only note (the T0–T8 timeline above is left intact — it was accurate at 2026-07-14). This
addendum corrects two forward-looking handoff claims that have since gone stale, so the log doesn't
teach a lie to a later reader (DOC-7). The live resume point is [`STATE.md`](STATE.md)._

- **"Still founder-blocked" is RESOLVED.** The founder cleared the scoring-model block on 2026-07-15.
  **Gemma 4 E2B (QAT-Q4, Apache-2.0)** now runs behind a supervised local `llama-server`
  ([ADR-0021](adr/0021-model-runtime.md), R-RUN-2) and the **golden-set eval harness is built and
  live/gating** (`pytest -m golden`; the founder's original false-positive case is a passing
  regression test — [ADR-0022](adr/0022-let-the-model-think.md)). The 3 validation gates and the
  supervisor are **done**, not blocked. Only the numeric ship-gate at scale (the Arabic bake-off +
  tightened golden thresholds) still waits on the founder's labeled Gulf CVs — see STATE.md "Next".
- **Still-open debt (unchanged):** the **durable/resumable batch runner (R-RUN-1 [P0])** — jobs are
  still an in-memory tracker, non-durable across a restart; the deferral is recorded in
  `application/use_cases/batch_runner.py` (module docstring, R-CODE-9). This remains tracked, not
  resolved.
