# 0024 — The screening wizard: one screen at a time, a pure reducer, honest origin

- Status: **Accepted — SHIPPED (2026-07-17)** on branch `wizard-and-classifier-hardening`. Built on
  Codex's review of the plan; live-verified end-to-end in the browser with the real model.
- Date: 2026-07-17
- Builds on: ADR-0016 (server-side approval), ADR-0018 (build-free ES-module front-end), ADR-0022
  (suggest/extract), ADR-0023 (the wrong-box classifiers).

## Context

The single long form asked for the JD, both criteria boxes, and the CVs all at once — the crowding
that let the founder paste a whole JD into the criteria box (ADR-0022). Splitting input collection
into a guided, one-screen-at-a-time flow reduces that error class and lets each classifier run at the
moment its text exists.

## Decision

A multi-screen **wizard**: Upload CVs → Job Description → Criteria → Analyse (quick test → start) →
Results. One screen visible at a time; a stepper shows progress; every screen has a Back.

1. **A pure, DOM-free reducer** (`static/js/wizard.js`): `reduce(ctx, event) -> {ctx, effect}` holds
   every flow rule and all invalidation; the controller (`main.js`) performs the named effects (the
   only place that fetches) and `wizard_view.js` renders. The flow logic is therefore node-tested
   (17 tests) off the DOM (ADR-0018 §3) — the DOM layer stays "dumb".
2. **JD is optional; skipping it makes criteria mandatory by construction.** The advance guard out of
   criteria is always `hasAtLeastOneCriterion`; a skipped JD prefills nothing, so only human-authored
   criteria can satisfy it. A JD, on **Next** (never on bare entry — the classifier needs text),
   runs `/rubric/suggest` (classify + draft); a "this may be a CV, continue?" warning is non-blocking.
3. **Origin by SNAPSHOT, not an input-event bit** (Codex): the criteria count as our own suggestion —
   so the server skips the wrong-box classify — only if a suggestion exists AND both boxes are still
   byte-identical to what suggest filled (`criteriaAreSuggested`). Any edit, or hand-typed text, is
   "typed" ⇒ classify. The reducer sends an **honest `criteria_suggested`** field (NOT an overloaded
   `force_criteria`, which stays a human *override* of a warning).
4. **Editing invalidates downstream** (Codex): any criteria change clears the assembled version, the
   approval, and any quick-test — a stale approved rubric can never be scored, and the server
   `_approved_rubric` + `rubric_from_stored` are the real gate (INV-8, ADR-0016/0022).
5. **Quick test (ADR-0024): a DETERMINISTIC single-CV preview**, gated to `> TEST_GATE_MIN_CVS` (5,
   server-injected `<meta>` like `MAX_BATCH_CVS`). It scores the **first** CV (not a random one — so
   it is reproducible, Codex) via the existing `/analyze`, shows a real scorecard, then reveals Start.
   `batch.js` split into `approveRubric` / `analyzeOne` / `analyzeAll`.
6. **The demo default criteria are deleted** from `index.html` (Codex/red-team): leftover
   `خبرة في Python / قيادة فريق` would have satisfied the mandatory-criteria guard and silently scored
   every candidate against demo text.

No new endpoint: the wizard changes only *when* the existing routes are called and adds the honest
`criteria_suggested` flag to `POST /rubric`.

## Consequences

- The working batch engine (`/rubric → approve → /batch → poll`, `results.js`/`evidence.js`) is reused
  wholesale; only its trigger points moved. `confirm.js`/`suggest.js` (the old single-page flow) are
  deleted; their reusable rendering lives in `wizard_view.js`.
- **Quick-test double-scores** the tested CV (it is re-scored in the full batch). Determinism
  (temperature=0 + seed) makes the two results identical, so it is wasteful, not wrong. Reusing the
  test scorecard in the roster (the founder's result-cache, ADR-0022 §11) is a deliberate follow-up.
- INV-8 approval stays a distinct server call on Approve; INV-5 shows every candidate; INV-1 stays
  build-free ES modules, no CDN; the Py↔JS contract check (ADR-0018) still passes.

## Stale-response hardening (red-team, 2026-07-17)

The reducer is pure and correct; every real defect the wizard red-team found was a client-side
async-ordering race — an effect (suggest / assemble / approve / test) resolving *after* the human had
typed, navigated, or Skipped. Two guards at different layers:

1. **A generation stamp in the controller — the primary, load-bearing guard.** `main.js` bumps `gen` on
   every dispatch; each effect captures `started = gen` before its `await` and drops its result if
   `started !== gen` after. It is the *only* guard that catches the same-screen race (edit-while-
   assemble, U1 — the screen never changed, so a screen check structurally cannot see it), and it
   subsumes every cross-screen race too (any navigation also bumps `gen`).
2. **Screen-guards in the reducer — a defense-in-depth backstop.** `suggestResult` acts only on the
   `jd` screen, `assembleResult` only on `criteriaEdit`, `approveOk` only on `criteriaReview`;
   off-screen they are no-ops. On the live paths the gen-guard already prevents a stale result from
   ever being dispatched, so these never *fire* in practice — they exist so the reducer is provably
   safe **in isolation** (it must not assume the controller is correct), and they are what the DOM-free
   unit tests can pin without simulating async timing. A stale approval therefore cannot flip
   `rubricApproved` from another screen even if the controller guard were removed (INV-8).

Abandoning or changing a JD also **sheds its now-stale suggested criteria** (`_shedStaleSuggestion`):
the boxes are cleared only when they still byte-match the suggestion; a human's own typed criteria
always survive (U3). Approve + Start are disabled across their `await` (no double-fire, finding 4).

**Every effect with two awaits re-checks `gen` after BOTH** (`fetch` *and* the body read): re-red-teaming
the fixes found `doSuggest` initially checked only after `fetch`, leaving a same-screen JD edit during
`resp.json()` able to land a suggestion drafted from the old JD (the screen stayed `jd`, so the
screen-guard could not see it). Both `doSuggest` and `doAssemble` now mirror each other — drop the
comment/line at your peril. (Controller effects are not node-tested — the zero-dep JS harness covers
the pure reducer only, ADR-0018 §3 — so this asymmetry was invisible to the green gate and caught only
by review; keep the two effects identical.)

**Coupling constraint (must stay true):** `criteria_suggested` lets the server *skip* the wrong-box
classify for our own unedited draft. That is safe **only because the classify is non-blocking** — a
warning the human overrides, never a hard gate. If a future change ever makes the wrong-box verdict
*block* assembly, this skip becomes a bypass and must be removed; the server's INV-8 approval, not this
flag, remains the real authorship gate. (`force_criteria` stays a distinct human *override* of a
warning; `criteria_suggested` is an honest *origin* signal — never conflate them.)

## Verified

Live in the browser, real model: upload → JD (real JD → classified as JD, criteria extracted) →
criteria (suggested-note; a CV pasted + typed → wrong-box warning; override → assemble) → review →
approve → run (6 CVs → test gate; quick test scored one CV; Start revealed) → roster. Back navigation
preserves data. Whole gate green (pytest 352 + JS 42 + classifier + golden 2 live). The stale-response
hardening above is pinned by 5 added reducer regression tests + the controller gen-guard.
