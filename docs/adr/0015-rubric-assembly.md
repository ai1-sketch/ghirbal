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
