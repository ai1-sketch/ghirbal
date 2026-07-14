# 0016 — Batch flow: effort ∝ risk, and server-side rubric approval
- Status: Accepted
- Date: 2026-07-14

## Context
The user must not "work in operations" — they drop data (a JD, ~200 CVs, typed must-haves; any ≥2) and the program
does the work. But INV-8 requires a human-approved rubric, and the current approval is unsound. Designed by the team +
a 2-lens red team (simplicity + security).

## Decision
**The whole product in one rule: confirmations = 1 iff a machine extracted criteria (a JD was dropped), else 0 — once
per batch, never per-CV. Effort is proportional to RISK, not CV count.**

Flow: **Drop (≥2 of 3) → [confirm once, only if extracted criteria exist] → run unattended → read 3 bands.**
- **Touchpoints:** typed-only = 0 (authorship == approval); JD present = 1 (machine-authored criteria → INV-8 gate +
  bias valve); re-run of an unchanged rubric = 0; edited rubric = 1 (new version hash voids prior approval). A typed
  criterion the bias detector flags escalates 0→1 (a one-item confirm) — so a typed "no women" still gets surfaced.
- **Results = 3 counted, always-visible bands** (INV-5): strong fits · needs-review · must-have-gap (a `groupBy` over the
  `must_have_gap`/`needs_review` booleans already on the Scorecard — not a subsystem). Evidence primary, number secondary.
  Editing a verdict recomputes coverage **in code** (INV-2) and re-bands the row. Unparseable CV → a first-class
  needs-review row, named, never a silent 0 (INV-4/5).

**Server-side approval (the KILL-1 security fix — the current `approved` is browser-only theatre):** today `RubricIn.approved`
is a **client-asserted boolean** that `score_cv` trusts — any local process POSTs `{"approved":true}` and scores 200
people with zero human touch. Fix: **approval is a server-side state transition.** The server assembles the rubric,
computes `version = hash(canonical requirements)`, stores it `pending`; `/analyze` refuses any hash not in `approved`
state; a separate Origin-checked `POST /rubric/{hash}/approve` is the **only** way to flip it. `approved` is dropped
from the wire — the client can never assert it or choose the hash.

**Companion security fixes (from the red team):**
- **CSRF (R-SEC-1):** a **missing** `Origin` on a mutating request is now **reject-by-default** (was: passed); add a
  same-origin token served in the page and required on every mutating call — this makes the approval gate un-forgeable.
- **Non-silent sanitization (INV-7→INV-5):** when `strip_invisible`/fence-breaking actually alters a CV, carry an
  `injection_suspected` signal → force `needs_review` so an injection-crafted CV is pinned in needs-review, never the
  least-read "strong fits" band.
- **No silent auto-reject (INV-5):** the gap band renders expanded/counted by default (collapse is a user action); any
  export carries the full roster with band labels ("shortlist: 6 of 200") — never a standalone list that erases the rest.

## Cut from v1 (simplicity red team — build only when real usage justifies, R-CODE-9):
coverage ranges (redundant with `percent|None` + counts); the fairness sample + its sqrt formula; automatic cross-source
dedup (the confirm screen is the dedup surface); per-requirement live narration (would force the scorer core to emit
intermediate events — coupling); gap sub-grouping (flat sorted band in v1). All are additive later behind the same seams.

## Consequences
- INV-8 becomes server-enforced, not browser-enforced — robust for a future adopter who writes their own client.
- Batch mechanics stay simple: a batch use-case enqueues, runs after the single approval, polls a coarse `done/total`
  counter, isolates per-CV failures. No streaming infra required for correctness.

## Amendment (2026-07-14): the band summary rides the snapshot (Phase 3, S1)
The v1 poll payload returned only `{cv_id, filename, scorecard_id, error}` per candidate, so the client re-fetched
`GET /scorecard/{id}` **per candidate** just to read the coverage % + review flags — 200–500 serial round-trips to draw
the roster, and a second fetch that could fail and wrongly blank a row. **Decision:** `_score_one` already holds the full
`Scorecard` it just scored; it now also emits a `BandSummary{percent, needs_review, must_have_gap}` — the exact scalars the
3 bands need — carried `BatchItem → BatchJobSnapshot → BatchItemOut.summary`. The roster and the export render from **one**
poll response; the per-item fetch (and its failure mode) is deleted. Full `evidence_quotes` are **not** carried — they are
fetched on demand only when a recruiter expands a row (Phase 3, S3). `percent` remains the code-computed `Coverage.percent`
(INV-2/3), `None` when nothing was assessable, never coalesced to 0 (INV-4). `batch_status_to_out` stays a pure
snapshot→DTO mapper — no repo access, no domain type on the wire (R-ARCH-6).
