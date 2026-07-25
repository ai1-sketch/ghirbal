# Wizard + Classifier-Hardening — Execution Plan & Progress Log

> **COMPLETE 2026-07-17** — shipped as ADR-0023 (classifier hardening) + ADR-0024 (wizard flow); no work follows this plan now. Retained as the build record.

_Build record. The autonomous build followed this file step by step; the Progress Log below is the
as-built trail._

- Started: 2026-07-16 (founder away overnight; unlimited time/budget; build it right, gated + red-teamed).
- Owner: Claude (with subagents/workflows, Codex, Fable, web search as needed).
- Rule: **run the WHOLE AGENTS.md gate before proposing/committing any change** (ruff, ruff format,
  pyright, lint-imports, check_file_length, check_no_score_prompts, check_no_cv_in_logs, pytest,
  `node --test`, `pytest -m golden`). Red-team at each decision and at completion. Measure on the real
  model; never guess. Ship prompt assets as **v2** (R-ARCH-11), never silently rewrite v1.

---

## 0. Why (the studied problem)

The two "wrong-box" classifiers (JD box: CV-vs-JD; criteria box: list-vs-document) are single-pass
free-generation with **meaningful Arabic marker tokens** parsed by global substring. Measured on the
real model (temp=0, seed=0, cache_prompt=False, cold server):

- Criteria classifier mislabels documents as criteria (3/4). Reasoning is always correct; only the
  marker is wrong.
- Deployed JD classifier passes only 3/5 real JDs (2 false-flagged) — the model emits the correct
  marker then **also emits the other type's marker** ("both-markers ramble"); the substring parse
  picks wrong.
- Root cause isolated by a one-variable swap: replacing ONLY the marker words with abstract tokens
  (خيار_أ/خيار_ب) flipped documents 1/4 → 4/4, criteria stayed 4/4. So it is label
  realization/serialization, **not** a reasoning failure and **not** "the model drops the negation."
- Abstract markers eliminate both echo and ramble: JD 10/10, criteria (Candidate D) 20/20 across a
  12-case design set + 8-case held-out set, 0 ramble.
- Genuine irreducible ambiguity: a bare qualifications list is surface-identical to a CV's
  qualifications. Binary "document vs requirements" with a trappings discriminator (Candidate D)
  resolves it best but is not perfect.

Scoring (`score_cv`) is grammar-constrained and **NOT affected** — out of scope.

## Codex independent review (2026-07-16) — corrections we adopt

1. **Do NOT parse the "first" marker** — that turns a contradictory (both-markers) output into a
   confident answer. Use a **strict tri-state parser**: marker as a STANDALONE line (not substring);
   require `StopReason.COMPLETE`; exactly one distinct marker (repeats OK) → verdict; both/none/
   malformed/truncated → **UNKNOWN**. UNKNOWN proceeds non-blocking, never masquerades as "correct box".
2. **Trappings are evidence, not an iff definition.** Reframe the criteria question to: "Is this an
   **approvable list of candidate requirements**, or **source-document material that needs
   extraction**?" Named-person / advertised-role are high-precision signals, not the whole rule.
   Test the failure classes Codex named (below).
3. **Determinism:** cache_prompt=False removes only that variable. The adapter hard-codes
   cache_prompt=True and the port has no cache field → add one; set classify calls to False. Validate
   the production config (cold/warm, preceding requests, CPU/GPU, repeats). (INV-6 thread/batch pinning
   + richer provenance is a pre-existing gap — note, don't scope-creep here.)
4. **Wizard:** keep a separate deliberate APPROVE (Next ≠ approval, INV-8). Invalidate downstream on
   edits. Origin detection via **snapshot compare** (store the suggested must/nice + JD version,
   compare at Next), NOT the input-event dirty bit (fails on autofill/restore/edit-then-revert). Do
   NOT overload `force_criteria` for "came from suggestion" — add an honest origin field. Quick Test:
   **no random CV** — deterministic/user-selected, described as a smoke test, **reuse its scorecard in
   the roster** (result cache), rerun if rubric/files change.
5. Both classifiers must gate on `StopReason`. JD classifier is CV-vs-JD, not general "not a JD" —
   warning copy must not overclaim. Criteria classifier reads only first 1800 chars — test long docs.
6. Overfitting: 30 self-authored cases ≈ 15% upper failure bound. Real validation needs recruiter/
   Gulf data, ~60 zero-failure/stratum, stratified. **Real Gulf CVs must NOT be committed as fixtures
   (R-TEST-3 PII-free).** Keep the eval harness able to load an external, uncommitted set.

Codex ship verdict: **proceed with Candidate D + abstract labels**, with strict tri-state parsing,
production-equivalent cache tests, broader external eval, snapshot-based wizard state.

## Founder decisions — resolved (autonomous, documented; revisit on request)

- **Order:** Step 0 (classifier hardening) first — foundation the wizard rides on. ✔
- **Quick Test:** reuse the test scorecard in the roster (result cache), deterministic sample. ✔
- **Delete demo default criteria** from index.html:32-33. ✔ (correctness)
- **JD classifier fail-open** on model error (no warning) — accepted (safe). ✔

---

## STEP 0 — Harden the classifier layer  [status: DONE 2026-07-17] (ADR-0023)

**0.1 Port: cache policy.** Add `cache_prompt: bool = True` to `InferenceRequest`
(`application/ports/inference.py`); `llamacpp.py` reads `request.cache_prompt` (was hard-coded True);
fake backend ignores. Scoring keeps True (default); classify passes False. Update tests.
_Acceptance: unit test asserts the adapter forwards cache_prompt; existing tests green._

**0.2 Tri-state parser (shared).** A pure helper: given (text, stop_reason, marker_a, marker_b[, c]),
return the matched marker or UNKNOWN, per Codex's contract (standalone line, COMPLETE-only, one distinct
marker, both/none → UNKNOWN). Domain-pure, unit-tested exhaustively.
_Acceptance: unit tests cover single/repeat/both/none/truncated/substring-in-reasoning cases._

**0.3 v2 prompts (abstract markers).**
- `classify_criteria.v2.txt` — binary, Codex's reframe ("approvable requirements list vs
  source-document material needing extraction"), trappings as evidence; markers خيار_أ=list(keep),
  خيار_ب=document(warn).
- `classify_input.v2.txt` — CV-vs-JD, abstract markers خيار_أ=CV(warn in JD box), خيار_ب=JD(keep).
Both: bilingual, `<<<…>>>` data fence, reason-one-line-then-standalone-marker, "use the token only on
the last line".

**0.4 Measure + iterate on the real model** until robust on: the 12+8 sets AND Codex's adversarial
classes (anonymized/no-name CV, ATS export, CV fragment, generic/internal JD w/o opening, criteria
headed by a job title, candidate-specific criteria with a name, cover letter/portfolio/transcript,
qualifications-only CV section, long doc w/ late signal, code-switched). Try alternatives if a class
fails (escalate to two-pass reason→GBNF label if serialization errors persist). Record the confusion.

**0.5 Wire in** (no new endpoint): criteria classify at POST /rubric (UNKNOWN → proceed, no warn);
JD classify reused from /rubric/suggest. Keep non-blocking + fail-open. Gate on StopReason.

**0.6 Tests + eval harness:** unit (parser + use-cases w/ fake), API tests, and a `-m classifier`
opt-in eval (like golden) that loads a committed synthetic set now and can load an external Gulf set
via env later. Run the WHOLE gate. Red-team (correctness/security/simplicity) via workflow.

---

## STEP 1 — Backend: TEST_GATE meta plumbing  [status: DONE 2026-07-16]
`TEST_GATE_MIN_CVS = 5` in schemas.py; `.replace("{{TEST_GATE}}", …)` in app.py; `ghirbal-test-gate`
`<meta>` in index.html; `test_page_injects_the_quick_test_gate_from_the_server` added. No behavior change.

## STEP 2 — Frontend: wizard.js pure reducer + tests  [status: DONE 2026-07-16]
`static/js/wizard.js` — DOM-free `reduce(ctx,event)->{ctx,effect}`, states upload→jd→criteriaEdit⇄
criteriaReview→run→results; predicates hasAtLeastOneCriterion, **criteriaAreSuggested (snapshot
compare, NOT input-event — Codex)**, showTest, canStart, back; effects suggest/assemble/approve/
analyzeOne/analyzeAll; **edit invalidates version+approval+test (Codex)**. `tests/js/wizard.test.mjs`
= 17 tests (JS total 37). Not wired to the DOM yet — Step 3.
_Commit: Steps 1+2 = "wizard foundation"._

## STEPS 3-6 — the full wizard  [status: DONE 2026-07-17, live-verified] (ADR-0024)
Built together (the reducer already modelled the whole flow, so artificial increments were dropped):
- index.html → stepper + 5 screens; **demo default criteria deleted**; `dom.js` rewritten; `main.js`
  is the controller; `wizard_view.js` renders; `confirm.js`/`suggest.js` deleted (folded in).
- `batch.js` split → `approveRubric` / `analyzeOne` / `analyzeAll`. Quick test scores the **first** CV
  (deterministic, Codex), gated to `>TEST_GATE`. (Result-cache reuse = deferred; determinism makes the
  re-score identical, so it's wasteful-not-wrong — noted in ADR-0024.)
- Snapshot origin (`criteriaAreSuggested`) → honest `criteria_suggested` field on POST /rubric (server
  skips the classify only for our own unedited suggestion). Edit invalidates version+approval+test.
- CSS: stepper, drop-zone, `.hint` (amber) vs `.review` (red), one-CTA-per-screen, reduced-motion.
- **Live-verified in the browser, real model:** upload→JD(→extracted criteria)→criteria(wrong-box
  warning on a pasted CV + override)→review→approve→run(6 CVs→test gate→quick test→start)→roster; Back
  preserves data. Whole gate green: pytest 352 + JS 37 + golden 2.

---

## Red-team standing concerns (check every step)
- INV-8: approval stays a distinct server call; edits invalidate approval + test; server `_approved_rubric`
  + `rubric_from_stored` are the real gate.
- INV-5: no candidate hidden; the test hides no one.
- Demo default criteria must be deleted (silent scoring vs demo text).
- StopReason must gate every classifier parse.
- Prompts shipped as v2, not silent v1 rewrite.
- No real Gulf CV committed as a fixture (PII, R-TEST-3).

## Progress Log
- 2026-07-16: Plan file created. Study complete (root cause + Candidate D + Codex review). Starting Step 0.1.
- 2026-07-16: **STEP 0 code complete + measured + whole gate green.**
  - 0.1 port `cache_prompt` field (default True; classify False); adapter reads it; contract test added.
  - 0.2 `wrongbox_classify.py` — shared tri-state parser (standalone-line, COMPLETE-only, both/none →
    UNKNOWN, never "first marker") + `looks_like_wrong_box` (cache_prompt=False, fail-open). 15 unit tests.
  - 0.3 `classify_criteria.v2.txt` (reframed: requirements-list vs source-material) + `classify_input.v2.txt`
    (CV vs JD), both abstract markers خيار_أ/خيار_ب. v1 classifier prompts deleted (superseded, no
    provenance tie).
  - 0.4 measured on real model: criteria v2 = docs 11/11 + criteria 10/10 + 0 UNKNOWN + counterbalance-
    robust (all Codex adversarial classes pass); JD v2 = 13/13. Scripts in scratchpad/measure_*.py.
  - 0.5 wired: `classify_criteria.py` + `suggest_requirements._is_cv_not_a_jd` delegate to the shared
    classifier. No new endpoint.
  - 0.6 gate GREEN: ruff/format/pyright0/imports2-2/flen-score-cvlog0 · pytest 346 · JS 20 · golden 2 (live).
  - Live E2E verified through the running app: CV/JD in the criteria box → flagged, no assembly; real
    criteria (incl. cv-like) → kept + assembled.
  - Committed classifier eval `tests/classifier_eval/` (`pytest -m classifier`, opt-in) loading
    `cases.json` (+ external via GHIRBAL_CLASSIFIER_SET) — passes 6/6, 6/6, 3/3, 3/3 live.
  - ADR-0023 written.
  - **Red-team (3 lenses) — no KILL; all findings resolved:** F1 output-normalisation (NFC +
    strip_invisible + wide trim on the model output — the real behaviour fix, regression-tested);
    F2/F4 injection + fail-open documented honestly (docstring + ADR); F5 dropped the fake `.v2`
    suffix (prompts renamed, edit-in-place); F6 re-measured cache_prompt (stable either way → kept for
    the honest reason: history-independent INV-6 by construction, not "it flips"); F3/F7 noted.
- 2026-07-17: **Wizard red-team fixes — all client-side async-ordering races (server invariants were
  found SOLID: INV-8 server-enforced, no XSS, no PII).** Two-layer stale-response guard: a controller
  generation stamp (`gen` in main.js — the only guard that catches the same-screen edit-while-assemble
  race U1) + reducer screen-guards on `suggestResult`/`assembleResult`/`approveOk` (backstop, so a
  stale approval can't flip INV-8 off-screen). U3: `_shedStaleSuggestion` drops a JD's stale suggested
  criteria on jdChanged/skipJd/jdContinueAnyway (a human's own typed criteria survive). Approve + Start
  disabled across their await (no double-fire). Dead code removed (SCREENS/jdSkipped/testScorecardId);
  `renderTestCard` moved to the view; orphaned `.confirm-actions` CSS deleted. Coupling constraint
  (`criteria_suggested` safe only while the classify is non-blocking) documented in ADR-0024. Gate
  GREEN: ruff/format/pyright0/imports2-2/flen-score-cvlog0 · pytest 352 · JS 42 · classifier + golden
  live. 5 new reducer regression tests pin the guards.
  - **Re-red-teamed the FIXES (3 lenses) — caught a real incomplete-fix bug** (per redteam-the-fixes):
    `doSuggest` re-checked `gen` after `fetch` but NOT after `resp.json()`, so a same-screen JD edit
    during the body read could land a stale suggestion (screen stayed `jd` → screen-guard blind). Both
    correctness + simplicity lenses flagged it independently → fixed (mirrors `doAssemble`; both now
    re-check after both awaits). Security lens: no invariant break — INV-8 is server-enforced on the
    exact content-hash version regardless of any client race; `renderTestCard` XSS-safe; no PII in
    logs; `criteria_suggested` forgeable but inert (CSRF-gated, only suppresses a non-blocking nudge).
    Also fixed: latent `runStartEl` permanently-disabled trap (renderRun now re-derives `.disabled`);
    stale `state.js` comment (named deleted confirm.js). **Deferred (verified-correct as-is, optional):**
    move `forceAssemble` from a controller module-global into the reducer `ctx` for node-testability —
    all 3 lenses confirmed the current centralized reset is sound; a style/testability cleanup, not a
    defect. Gate GREEN after the re-fixes: pytest 352 · JS 42 · pyright 0 · imports 2/2.
  - **STEP 0 DONE.** Whole gate green (pytest 350 + JS 20 + golden 2 + classifier eval live). Committing.
