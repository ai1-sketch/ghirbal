# 0015 — One rubric assembled from ≥1 sources (no "modes")
- Status: Accepted
- Date: 2026-07-14

## Context
The user supplies any ≥2 of {job description, CVs, typed must-haves}. Naively this looks like several "modes"
(must-have-only, JD-only, both), and every extra code path is a place a guardrail (sanitization, INV-8 approval,
the score predicate) can be silently skipped. Studied deeply by the specialist team + a 3-lens red team.

## Decision
**There are no modes.** There is one operation — `assemble_rubric` — plus the existing `score_cv`. "≥2 of 3" is just
their preconditions: assembly needs **≥1 criteria source** (typed and/or JD); scoring needs **a CV + an approved
rubric with ≥1 requirement**. A CV with no criteria is **rejected** (never synthesise criteria from the CV — a
candidate-authored rubric is the ultimate injection).

- **`domain/rubric_assembly.py` — a pure fold** (beside `compute_coverage`): `RequirementDraft{text, category, source}`
  (no id, no `approved` — a draft is unrepresentable-as-scorable, R-CODE-2) → `assemble_rubric(drafts) -> Rubric`:
  must-have-first stable order → assign `R1..Rn` (system-generated ASCII, never derived from JD/user text) → content-hash
  `version` (INV-6, includes `source`) → **`approved=False` always** (INV-8; assembly never approves) → `EmptyRubric`
  on empty. **No dedup/normalise/conflict machinery** — the human approval gate is the dedup surface; a lossy Arabic
  normalise key would silently over-merge distinct requirements (عُمان vs عمّان) and demote a must-have (cut on the
  simplicity red team's recommendation; add only if a real duplicate shows up — R-CODE-9).
- **`RubricSource` on `Requirement`** (defaulted `TYPED`, additive/R-ARCH-10-safe): needed by the approval gate (typed
  vs from-JD badges) and the bias valve. The scoring core (`score_cv`, `compute_coverage`) stays origin-blind.
- **Typed must-haves are human-authored → authorship == approval** (still pass the sanitising gate); only **model-extracted**
  criteria (from a JD) are machine-authored and always default `NICE_TO_HAVE` — the human alone promotes to `must_have`.
- **JD→requirements extraction** (Increment B) is a second call to the **existing `InferenceBackend` port** (no new port —
  4th ADR-0011 proof), emitting requirement TEXT the human approves; INV-2 for extraction is a *code* property ("code
  never interprets extraction output numerically"), not the structural grammar guarantee scoring has.

## Consequences
- The guardrails run identically in every combination — no `if mode == X: skip_approval` to forget.
- **must_have_gap tightened (a real KILL fix):** a must-have judged anything other than `supported` (incl. `partial`,
  `unassessable`) now flags the gap — a hard gate that is not clearly met must reach the human (was silently passing).
- v1 = Increment A (CV + typed must-haves, no model). Increment B (JD extraction + bias detector) needs sign-off + a
  red-team gate. Additive throughout; `compute_coverage`/`score_cv`/`scoring_grammar` untouched in shape.

## Update (2026-07-20) — Increment B provenance IMPLEMENTED (founder-approved, 3-red-teamed)
The JD-extraction assist (`/rubric/suggest`, ADR-0022) had shipped, but its provenance HALF had not:
every submitted line was stamped `TYPED`, so `RubricSource.JD_EXTRACTED` had **no producer** and the
approval gate could not badge machine-authored text. Now wired end-to-end:
- **Per-line, by verbatim match.** The wizard forwards its suggestion snapshot; a submitted line whose
  text (after the shared invisible/whitespace strip) is one of the model's drafted lines is
  `JD_EXTRACTED`, else `TYPED`. Matched against the **UNION** of both suggested boxes, so a suggested
  line the human PROMOTED across boxes stays machine-authored. Any human edit (one byte) flips a line
  to `TYPED` — the safe direction (claims LESS AI origin, never more).
- **The gate badges it.** `renderCriteriaReview` shows a muted "من الوصف" tag on `jd_extracted`
  criteria (never the red of a must-have gap); `SOURCE_AR` mirrors the enum and is pinned by the same
  Py↔JS contract test as bands/verdicts/categories.
- **"default NICE / human promotes" is SUPERSEDED by ADR-0022's two-box suggest.** The model already
  proposes MUST *and* NICE lines and the human's box placement IS the category decision, so provenance
  is orthogonal to category (a `jd_extracted` line can be a must-have). Source stays scoring-blind
  (INV-8) and is already part of `version` (INV-6), so a rubric's provenance is part of what a human
  approved — two rubrics with identical text but different origin are correctly distinct versions.
- **Not an INV-8 change.** The human still edits every line and approves at the gate; the badge is an
  additive trust signal, never a gate.

### The badge is a best-effort UX hint — NOT a security or fairness guarantee (3-red-team honesty note)
Like the injection detector (ADR-0025) and grounding (ADR-0027), this is a bar-raiser, not a proof:
- **Client-asserted.** The snapshot is supplied by the browser; the server keeps no record of what
  `/rubric/suggest` returned. A modified client can forge provenance either way. This is *cosmetic*,
  not a breach: the tool is single-user and local (the party forging the hint is the party it is shown
  to), scoring is source-blind (INV-8), and the human approves every line regardless — so a forged tag
  moves no number and rejects no one. Provenance is hashed into `version` (INV-6), so once approved it
  cannot be tampered without failing the read-path recompute (`rubric_serde`).
- **Never read "no badge ⇒ human-authored ⇒ trusted."** A kept-verbatim machine line that differs from
  the snapshot by interior whitespace (the strip normalises edges + invisibles, not interior spaces),
  or after the flow below, shows as `typed`. Absence of the badge means "not proven machine-drafted",
  not "proven human". The badge only ever ADDS scrutiny; its absence removes only a reminder.
- **Known cosmetic limit (safe direction).** If the human edits ONE box then re-navigates through a
  step that sheds a stale suggestion (`wizard.js _shedStaleSuggestion` on a JD change / Skip / continue),
  `ctx.suggested` is dropped while the still-verbatim box is kept, so those lines fall back to `typed`.
  It UNDER-claims AI origin (never over-reassures) and the human was already warned the criteria were
  AI-drafted on the edit screen. Not worth coupling the cosmetic per-line snapshot into the
  security-adjacent wrong-box-skip reducer (butterfly risk) to recover a second reminder.
