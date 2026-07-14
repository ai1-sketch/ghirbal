# 0004 — Evidence-first scoring; coverage % computed in code
- Status: Accepted
- Date: 2026-07-13

## Context
A small quantized model asked directly for a match "percentage" produces unstable, arbitrary, unexplainable numbers — unacceptable for a hiring-adjacent tool. Yet the percentage is the headline feature users want.

## Decision
The model judges **each JD requirement** in five states (`supported | partial | unsupported | contradicted | unassessable`) **with evidence anchored to an application-generated block ID** in the CV text (not a regenerated quote, not a line number). The **code** then computes the **requirement-coverage %** deterministically from those verdicts and the human-approved rubric weights. The model never emits a number. Invalid/missing anchors or weak extraction → **review**, never a silent score. (Invariants INV-2, INV-3, INV-4, INV-6, INV-8.)

## Alternatives considered
- **Ask the model for the % directly** — the user's first instinct; simple but unstable, arbitrary, and undefendable. Rejected — the same UX (a %) is delivered, but produced defensibly.
- **Model emits line numbers as evidence** — LLMs are unreliable at exact line numbers; block IDs (which the model only copies) are robust. Rejected.

## Consequences
- Scores are stable, reproducible (under recorded config), explainable, and auditable.
- Requires a segmentation/block-ID stage and a per-document grammar restricting output to valid IDs/enums.
- The rubric must be human-approved and versioned before scoring (INV-8).
- Label everything the "applicant's claim", not verified fact.
