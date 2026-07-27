# Remediation Plan 2 — killing the 60-agent audit findings at the root

Status: **in progress** · Baseline commit `7524051` · Audit report: 215 verified findings across 28
specialties (`docs/adr/` + the hostile-audit artifact). This plan is the contract for fixing them.

## The governing principle

215 findings collapse to **~135 distinct work items** once near-duplicates (the A/B pair, and the
same root cause reported by several specialties) are merged. We do **not** apply 135 blind patches.
The verify pass ran at a 2.3% refute rate — low enough that false positives certainly remain, and
"fixing" a non-defect *creates* a defect. So the rule, per the founder's decision, is:

> **Re-verify every item by reading the real code. Fix the real ones at the root. For anything that
> proves NOT to be a defect, record the proof in the dismissal register below — never a silent skip,
> never an excuse.** (Precedent: the `batch_score.py` filename-logging finding was rated HIGH by the
> verifier; reading it showed it logs only `Path(name).suffix` with an explicit PII-safe intent →
> downgraded to LOW with evidence, not "fixed".)

## Per-fix protocol (non-negotiable, every single item)

1. Read the cited code, its neighbours, and the relevant ADR — understand the root, not the finding's
   wording.
2. Confirm the defect yourself, or dismiss it with evidence.
3. Fix the **root cause**, not the symptom. Match the nearest sibling's shape (INV/R/H house style).
4. **Three red-teams, concurrently**: correctness · security-privacy · simplicity-YAGNI.
5. Address their findings; if the fix changed materially, **red-team the fix again** (this caught two
   real bugs on a prior pass).
6. The **whole gate**, green, in a **clean environment** (`GHIRBAL_*` stripped) — see below.
7. Behavioural self-verification wherever a runtime surface exists (drive it, observe it).
8. Conventional commit citing the rule IDs upheld.
9. Parallel streams work in **isolated git worktrees**; **one owner per hot file** — two streams
   never touch the same file.

The regression oracle is the clean-env gate:
```
ruff check . && ruff format --check . && uv run pyright && uv run lint-imports \
  && uv run python scripts/check_file_length.py && uv run python scripts/check_no_cv_in_logs.py \
  && uv run python scripts/check_no_score_prompts.py && uv run pytest -q \
  && node --test "tests/js/**/*.test.mjs"
```
(As of Wave 0 the suite is hermetic, so a polluted machine env no longer changes the result.)

## Execution model

Branch **per wave** (`remediation-wave-N-*`), merged to `main` only after that wave's red-teams and
the clean gate pass. `main` stays releasable; each wave is a coherent review unit. Autonomous across
waves with a report after each; stop only for a genuine judgement call.

---

## Waves (ordered by blast radius + dependency, not naive severity)

### Wave 0 — Solid ground *(blocks everything)*
The gate must be trustworthy before any fix, or every later signal is misread (butterfly effect).
- **Hermetic tests.** `Settings()` read the ambient `GHIRBAL_*` env; the founder's machine now
  carries a persisted config, so 4 config tests failed there while passing in CI. Fixed with an
  autouse `hermetic_env` fixture that strips `GHIRBAL_*`, exempting the opt-in evals **by file
  location** (not by marker — a stray eval marker on a unit test must not grant it the real env),
  plus a module-scoped canary that makes the lock-in test fail in CI if the fixture is ever
  weakened. **Twice red-teamed (6 agents).** Round 1 found the lock-in test was vacuous in CI
  (canary fix); round 2 found the first cut over-corrected (a helper module + tautological guard
  tests) AND that a marker-based exemption was location-blind — both resolved by the location-based
  design, which closes the hazard structurally and deletes the machinery. *Status: DONE, merged.*

### Wave 1 — The three verified HIGH root causes — **DONE, merged** *(each 3-red-teamed, then re-red-teamed after the founder's protocol)*
The process paid for itself: the red-team **KILLED** the first cut of 1B (a non-ASCII ratio that
would have mangled European names into Arabic — the mirror of the bug), and my own first
measurement was biased. Reworked and re-red-teamed to a run-of-3-Arabic-letters gate. 1C's core
atomicity was sound; the re-red-team added three hardenings (refuse an unverifiable DB, guard the
rollback so a full-disk error isn't masked, a statement-split guard test). 1A was sound on every
path; hardened with an infer()-path proxy test. 15 red-team agents across the wave.
*(Original plan for the three streams, for the record:)*
Personally verified by reading/running the code.
- **1A · INV-1 proxy leak.** `inference/llamacpp.py` builds `httpx.Client` with `trust_env=True`
  (default); proven empirically that with `HTTP_PROXY` set, the loopback POST — the whole CV prompt —
  is routed through the proxy. `bootstrap/model_server.py` `urllib` health probe is proxied too. Root
  fix: `trust_env=False` on the client + a proxy-less opener for the probe, with a test that asserts
  no proxy transport is chosen under a set `HTTP_PROXY`.
- **1B · Arabic fairness.** `parsing/text.py` `_arabic_ratio` puts ASCII letters in the denominator,
  so a majority-English bilingual Gulf CV in cp1256 falls below 0.3 and is decoded as cp1252 mojibake
  — the same class as the ADR-0026 bug this code was written to fix. Root fix: compute the ratio over
  the discriminating (non-ASCII) characters only; test with real bilingual samples.
- **1C · Data safety.** `persistence/migrations.py` `executescript` implicitly commits, so v3 DDL is
  durable while `schema_meta` still says v2; a crash in the gap re-runs the non-idempotent
  `ADD COLUMN` → permanent brick of a DB holding real scorecards. Root fix: one atomic transaction
  spanning the DDL and the version bump, no `executescript` force-commit; test the crash-in-the-gap.

### Wave 2 — Enforcement & SSOT *(prevent future rot — founder priority)* — **in progress**
**Done:** **2A** the architecture lock now has teeth — `scripts/check_core_purity.py` (an allowlist:
domain+application may import only stdlib + ghirbal), wired into CI + the gate + a self-test, with
the over-claiming docs (ADR-0010, STATE.md) corrected; the old import-linter "Domain is pure"
contract was a 4-name blocklist that `import httpx` in the core slipped past. **2B (partial):** dead
`_MUTATING`/`Handler` in `app.py` deleted (live copies are in `middleware.py`); `batch_runner`'s
Band-value string literals single-sourced to the enum; ADR-0012 marked **Superseded by ADR-0026**
(pypdfium2 → PyMuPDF); ADR-0021 context 8192 → 32768 (per ADR-0022 §9); a wrong-box marker SSOT
contract test (Python `EXPECTED`/`WRONG_BOX` ↔ the two prompt assets — an inherent code↔asset
duplication that can only be pinned, not single-sourced).

**Remaining LOW SSOT (precise, for a continuation — verify each, fix real, document non-defects):**
- `scripts/setup_model.py` re-implements the app-data-dir rule that `bootstrap/settings.py` owns, and
  carries a dead duplicate manifest entry — single-source the dir rule, delete the dead entry.
- `suggest_requirements._split()` hardcodes the `MUST:`/`NICE:` markers that `extract.v1.txt` defines
  independently — pin or share.
- `static/js/vocab.js` duplicates three band labels between `BAND_AR` and `SECTIONS[].title`.
- `docs/SSOT-AUDIT.md` has itself drifted — routes to deleted files, ADR index stops ~11 ADRs early.
- `MAX_CV_TEXT_CHARS` (200k) is never applied by `TextDocumentParser` the way pdf/docx apply it
  (also in the Wave 1 backlog).

*(Original plan detail:)*
- **2A · Architecture guard has no teeth.** The import-linter "Domain is pure" contract is a 4-name
  *blocklist*, so `import httpx` in the domain and `import fastapi` in the application both pass CI
  (proven by execution). Replace with an *allowlist* core-purity check (stdlib `ast`, only
  stdlib+`ghirbal` allowed in domain/application), wired into CI + the gate; correct the 3
  over-claiming doc lines. This is the exact AI-rot defence the founder cares about.
- **2B · SSOT cluster.** app-data-root defined twice (`setup_model.py` vs `settings.py`); dead
  `_MUTATING` + `Handler` alias in `app.py`; `_POINTS` vs `NON_CITING_VERDICTS` hand-typed twins;
  `GHIRBAL_HOST=::1` passes validation then 400s every request; `MANIFEST["llama_version"]` bump is a
  silent no-op on existing installs. Single-source or delete each.

### Wave 3 — Correctness MEDIUMs, per-subsystem streams *(parallel, one owner per hot file)*
- **3A · parsing** — `pdf.py` hidden-text detector's `except` catches zero MuPDF classes (never
  fires); `text.py` residual edge cases.
- **3B · entailment** — `onnx.py` (11 findings, one pass): quantity guard misses Arabic's 2nd plural
  of "year" and is defeated by tatweel/harakat the domain already strips; 512-token truncation.
- **3C · domain/cv** — (13 findings, one pass): injection rules cover the imperative shape but not the
  authority-assertion shape; NFD-normalisation gaps.
- **3D · persistence** — beyond migrations: `close()` semantics, schema-version column handling.
- **3E · http + middleware** — body-limit edge cases, error-status mapping, dead code in `app.py`.
- **3F · frontend** — `wizard_view.js` (15, one pass): coverage % formatted three ways; verdict chip
  hand-built instead of `dom.chip()`. `main.js` `doSuggest` fabricates a classifier verdict on any
  HTTP failure (INV-4-adjacent).
- **3G · bootstrap** — `settings.py`/`model_server.py` residual MEDIUMs.
- **3H · build/ci + setup_model** — manifest/version handling, CI gate completeness.

### Wave 3 — Correctness MEDIUMs — **in progress**
A 10-agent verification workflow re-checked the 90 deduped MEDIUM findings against the current
(post-Waves-0/1/2) code: **51 CONFIRMED, 4 already-fixed, 4 false-positive, 4 conceded** (the
classified worklist was session-local; the CONFIRMED items are enumerated in the Done sections
below). Fixing the CONFIRMED ones, highest-value first, not the raw audit list.

**Done, merged / committed on the wave branch:**
- **bootstrap/settings** — `GHIRBAL_HOST=::1` accepted-then-bricked (refused now); `_default_data_dir`
  fell back to a CWD-relative `./Ghirbal` (absolute per-user path now); + tests that close the audit's
  S02 "the INV-1 host validator has zero tests" gap.
- **Arabic detector + entailment (market-critical)** — `domain/cv.py`: the Arabic injection
  patterns carried harakat while the input is stripped of harakat, so the authors' own keywords
  (صنّف، عُدّ، مؤهّل) were DEAD (HEAD returns False for them). Fix: author the patterns
  decoration-free, share one SSOT strip (`strip_arabic_decoration`), and a contract test keeps them
  decoration-free. Red-team then caught a HIGH false-positive: the revived plain forms (`عد`, `علم`)
  are substrings of common words (`بعد`, `تعلم`), so ordinary Arabic prose false-flagged — fixed by
  `\b`-anchoring the verb groups and dropping the `علم`/"science" homograph; 5 in-domain FP shapes
  added to the corpus. `entailment/onnx.py`: bare `\d` matched cert codes ("ISO 27001") and
  silently DISABLED grounding for every numbered cert; the guard now keys on the duration unit and
  normalizes harakat so accusative/dual forms (`عاماً`, `عامان`) skip too; عام/أشهر polysemy
  over-skip is a documented, deferred KNOWN LIMIT. ADR-0025 + ADR-0027 corrected; 3 red-teams each,
  clean gate + entailment eval 15/15.

**Done (committed on the wave branch):**
- **parsing/pdf.py** (S-pdf 8/9/10, 7a0ebf8) — uncaught MuPDF FzError -> clean ExtractionError;
  page-area DoS bounded + get_bboxlog op-count bomb removed; the OCR false-positive "fix" was a
  red-team KILL (hidden content behind a 1 KB image) so it was REVERTED (OCR layers flag for review,
  safe/documented). Detector rewritten to one EFFECTIVE-contrast test (colour distance x opacity):
  closed a mode-7 clip evasion + the sub-threshold-alpha class; every can't-verify path fails CLOSED.
  Documented CEILING: occlusion by an opaque cover (needs a render-diff detector, FP-risky) -- pinned
  in a KNOWN_LIMIT test, ADR-0026. Two red-team rounds.

## OPEN SECURITY FINDING (tripwire) — PDF occlusion (INV-7 / R-SEC)

**Disposition: FIX (deferred to the vision/OCR milestone), NOT accepted.** The hidden-text detector
cannot catch text OCCLUDED by a later OPAQUE object (a cover box/image reads as the span's own
background). Pre-existing, KILL-severity for hidden CONTENT (>90% attack class), documented honestly
in ADR-0026 + a pinned `KNOWN_LIMIT` test. Two independent reviewers (Fable + a security reviewer)
and the founder chose: document + move on, but **track hard** — because this is an AGPL/public repo,
the ADR + test are effectively a published exploit recipe, so it must not calcify into accepted wisdom.

- **Owner:** the vision/OCR milestone (the real fix reuses its raster/OCR machinery).
- **Triggers (either fires -> escalate immediately):** (a) render/OCR/raster machinery lands for any
  reason; (b) a stuffed/occluded CV is observed in real intake OR the golden/classifier evals show a
  stuffed CV clearing the pre-filter.
- **The real fix (design, not a patch):** a CHANNEL COMPARATOR — does what the extractor reads match
  what the renderer shows (rendered pixels / OCR vs extracted text). Subsumes occlusion, textured
  covers, white-on-white, and unknown future tricks.
- **Measured-first interim candidates for the ticket (NOT render-diff — a rejected fragile proxy):**
  (1) a **z-order structural check** (flag a text span an opaque fill/image is painted OVER; catches
  the textured-cover variant, fails closed; measure FP on table-cell fills / watermark layers first);
  (2) **evidence-crop rendering** — show the source-page crop beside each evidence block so the human
  sees the pixels (upgrades INV-5 from "reads the extraction" to "sees the render"; highest leverage,
  defeats all hidden-content variants generically).
- **Honest INV-5 note:** the evidence panel currently shows EXTRACTED text, so hidden content reads as
  a normal line to the reviewer -- they only catch it by opening the PDF. That is exactly what the
  evidence-crop item fixes, and why it is the highest-value entry on this ticket.

- **bootstrap/model_server.py + _winjob.py + check_no_cv_in_logs.py** (S-model 3/23/46/47 + #7,
  6739a6e) — llama-server stdout/stderr went to DEVNULL (every startup failure invisible); now a
  bounded UTF-8 ring, surfaced on failure. Red-team KILL: text=True inherited cp1252/strict on
  Windows -> the Arabic kasra killed the drain thread -> the child deadlocked on a full pipe (180s
  hang) on our own data; fixed by pinning utf-8/replace. GPU-probe non-zero exit is now a logged CPU
  fallback. _winjob no longer returns a truthy handle when the Win32 bind failed. The log-guard now
  refuses a bare exc / str(exc) as a %-arg (the sink strips only exc_info=) and denylists the ring.
  Three red-team rounds; integration test proves no deadlock.

**Remaining CONFIRMED (in `wave3_confirmed.json`, by value):** parsing/pdf.py (OCR'd PDF flagged as
injection; hidden-text `except` catches nothing; **page-AREA DoS** — an ~850-byte PDF → a 622 MB
pixmap); `scripts/check_no_cv_in_logs.py` (a raw exception object can carry CV text past the gate —
R-PII-1); `model_server.py` (stdout+stderr → DEVNULL hides every startup failure — R-RUN-2 [P0]);
`setup_model.py` (an interrupted download bricks setup; a MANIFEST version bump is a no-op);
`rubric_inputs.py` (model-drafted criteria stamped `RubricSource.TYPED`); `check_no_score_prompts.py`
(INV-2 guard misses plural/inflected stems); the frontend cluster (RTL filename transposes the
coverage %; CSV formula-guard first-char-only; a failed batch dead-ends the wizard); and a set of
test-quality gaps (INV-1 provider assertion skip-gated; the `/batch` grounding seam untested).

### Wave 4 — Verify-then-fix the unverified + LOW + dead code + doc drift
- **S29 (docs) + S30 (business logic)**: their verifiers died on the session limit — verify each
  first, then fix the real ones. README front door, ADR-0012 status, the ADR index stopping at 0016,
  STATE.md counts.
- Dead code (`restart` reducer handler, `_MUTATING`, `Handler` alias), remaining LOW across
  subsystems.

*Status: RECONCILED (2026-07-21). The lost S29/S30 finding-text was replaced by a fresh Codex
re-audit that re-derived the not-recently-hardened surface — 9 confirmed defects, fixed at the root
(Wave-4 merge `85337d1`). Of the listed items: README front door — already fixed (says "Built and
running"); ADR index / ADR-0012 status / the `restart` reducer handler — fixed in the Wave-3
continuation; `_MUTATING` and the `Handler` alias — NOT dead (both are live/used at middleware.py),
so the plan mislabelled them and nothing is removed; STATE.md counts / doc drift — fixed here
(2026-07-21). Remaining LOW across the CHANGED surface is covered; a sweep for LOW in the UNTOUCHED
files is folded into Wave 5.*

### Wave 5 — Whole-project adversarial re-audit
A fresh red-team over the **changed surface** (the "red-team the fixes" lesson), a final clean-env
gate, and a live smoke test of the whole product. Only after this: "the project is sound."

*Status: changed-surface part DONE (2026-07-21). The Wave-4 fixes were red-teamed (3 lenses) AND
re-red-teamed, plus an independent Codex re-audit and a 3rd-model (Gemini 3.1 Pro) review — three
model families, no shared blind spot. Final clean-env gate green (581 Python + 46 JS, entailment
17/17 on the real mDeBERTa); a live end-to-end smoke test passed 10/10 (a hidden-content DOCX flows
through to `needs_review` over real HTTP + SQLite). IN PROGRESS: the WHOLE-PROJECT (not just
changed-surface) adversarial re-audit of the untouched subsystems — Codex-owned, human-supervised.*

---

## Dismissal register (findings proven NOT to be defects — with evidence)

| Finding | Where | Why it is not a defect (evidence) |
|---|---|---|
| Filename logging leaks PII (rated HIGH) | `batch_score.py:126` | Logs only `Path(name).suffix` (the last extension, e.g. `pdf`) with an explicit `# PII-safe` comment; a real leak needs a pathological filename. **LOW**, not HIGH. |
| CSV formula guard is "first-char-only" | `export.js:8` `csvCell` | First-char IS the correct model — Excel/LibreOffice/Sheets auto-evaluate only when `= + - @ \t \r` is the LITERAL first cell char. The set is the complete OWASP CSV-injection set; the guard runs BEFORE RFC-4180 quoting (so the `'` prefix survives), and every structural char (`" , \r \n`) forces quoting (no cell/row breakout). Security red-team tried leading whitespace/NBSP/BOM/zero-width, guard-then-quote order, and formula+separator combos in all three apps and could NOT bypass it. **Not a defect** (verified Wave-3-continuation). |
| *(appended as the waves proceed)* | | |

## Backlog surfaced by Wave 1's red-teams (route to later waves — not silently dropped)

- **Wave 3 (bootstrap):** `LlamaServerSupervisor.base_url` builds `http://{host}:{port}`; with
  `host="::1"` (which `settings.py` admits) this yields the malformed `http://::1:PORT` — IPv6 needs
  brackets `http://[::1]:PORT`. Pre-existing; the audit also flagged it as S02/S25.
- **Wave 4 (persistence operability):** a migration *refuse* aborts the whole server boot with no
  recovery flow — make it a loud, actionable operator path (restore / reset), not a dead end. And the
  oldest pre-`checksums` `schema_meta` shape crashes with `no such column` *before* the guard runs —
  probe `PRAGMA table_info` and raise the same actionable message. Both pre-release, LOW.
- **Wave 3/4 (parsing):** `TextDocumentParser` never applies `MAX_CV_TEXT_CHARS` (200k) the way the
  PDF/DOCX parsers do — bounded by the byte budget, but worth matching the siblings.
- **Encoding residual (documented, not a bug):** the run-gate loses an isolated ≤2-letter Arabic
  token in an otherwise-Latin CV, and a rare 3-consecutive-uppercase-accent cluster — inherent to
  byte-level guessing, pinned by tests. Revisit only with a real labelled corpus.
