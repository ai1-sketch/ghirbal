# 0023 — Wrong-box classifiers: abstract markers + a strict tri-state parser

- Status: **Accepted — Step 0 SHIPPED (2026-07-16)** on branch `wizard-and-classifier-hardening`.
  Part of the wizard build (see `docs/WIZARD-BUILD-PLAN.md`). Independently reviewed by Codex.
- Date: 2026-07-16
- Relates to: ADR-0022 (the two wrong-box classifiers were added there as an assist).

## Context

Ghirbal has two "wrong-box" assists that warn (never block, INV-8) when a recruiter pastes the wrong
thing into a box: a CV into the **job-description** box, or a whole document (CV/JD) into the
**criteria** box. Each was a single free-generation pass that reasoned one line then emitted a
**meaningful** Arabic marker (`سيرة_ذاتية` / `وصف_وظيفي` / `معايير_فرز` / `مستند_كامل`), read by a
global substring test.

Measured on the real model (temperature=0, seed=0, cache_prompt=False, cold server), both were
unreliable — and, crucially, **not because the model reasons wrong**:

- **Criteria classifier:** mislabelled 3 of 4 clear documents as criteria. The reasoning was always
  correct ("this is a job description, not a list of requirements") but the emitted marker was
  `معايير_فرز`. Isolated by a one-variable swap: replacing ONLY the marker words with abstract tokens
  flipped documents 1/4 → 4/4, criteria unchanged. So the defect is label **realization**, not
  semantics — and it is NOT "the model drops the negation" (the founder was right to reject that).
- **JD classifier:** passed only 3/5 real JDs. Raw output showed the correct marker emitted first,
  then the OTHER type's marker on the next line (`…وصف_وظيفي\n\nسيرة_ذاتية`) — a "both-markers
  ramble". The substring/last-line parse then picked the wrong one.

Two failure modes, both caused by MEANINGFUL markers: **lexical echo** (the marker word is a concept
the reasoning uses, so it can be emitted regardless of the conclusion) and **both-markers ramble**
(after the correct marker the model lists the alternative type-word too).

The scoring path (`score_cv`) is grammar-constrained and was never affected.

## Decision

1. **Abstract, meaning-free markers.** Both classifiers emit `خيار_أ` (the box's EXPECTED content) or
   `خيار_ب` (the WRONG-BOX thing to warn about), decoded to meaning in code. An opaque token appears
   in no natural reasoning, so it cannot be echoed, and when the model repeats/rambles it repeats its
   ONE chosen token rather than listing both. Measured: 0 ramble; criteria 21/21, JD 13/13, incl.
   every adversarial class Codex named (anonymised/ATS CV, generic JD w/o an opening, cover letter,
   long doc with a late signal, cv-like/title-headed criteria); polarity counterbalance robust.
2. **Strict tri-state parser** (`wrongbox_classify.parse_verdict`, per Codex): a marker counts only as
   a STANDALONE line; the generation MUST be `StopReason.COMPLETE`; exactly one distinct marker wins;
   **both / none / truncated / looping → UNKNOWN**. We do NOT "pick the first" marker — that would
   launder a self-contradictory output into a confident answer. UNKNOWN fails OPEN (proceed, no
   warning) and never masquerades as "the box is correct".
3. **Reframed criteria question** (Codex): not "criteria list vs a `مستند_كامل`" (an abstract
   superordinate the reasoning never names) but "is this an approvable **requirements list**, or
   **source-document material that needs extraction**?" Named-person / advertised-opening are
   HIGH-PRECISION EVIDENCE, not an iff-definition — a bare qualifications list with no name and no
   advertised opening stays a requirements list, even if it mentions experience/degrees.
4. **`cache_prompt` on the inference port.** Default `True` (scoring keeps prefix reuse); the classify
   calls pass `False` so a borderline binary verdict cannot flip on a reused-vs-fresh KV prefix
   (INV-6). This removes prefix reuse as a determinism variable for the classifiers; it does not, by
   itself, guarantee bitwise determinism across hardware/threads (a pre-existing INV-6 gap, out of
   scope here).
5. **Shared use-case** `wrongbox_classify` hosts the parser + the one classify call; `classify_criteria`
   and `suggest_requirements._is_cv_not_a_jd` build their own prompt and delegate. This is a genuine
   3rd site (criteria box, JD box, and a future CV box), so consolidating is not a premature
   abstraction (R-CODE-9). The classify prompts (`classify_criteria.txt` / `classify_input.txt`) are
   plain data assets edited in place — they are **not** loaded through a version-aware port and never
   enter a scorecard's provenance (unlike `judge`/`extract`, which carry `PROMPT_VERSION`), so they
   carry **no `.vN` suffix** (red-team F5); the superseded v1 prompts are deleted (R-ARCH-11 governs
   provenance-versioned assets — these are neither).

## Red-team (3 lenses: correctness / security / simplicity, 2026-07-16) — no KILL; all findings resolved

The parser is safe-by-construction on the only dangerous direction (it returns WRONG_BOX only on a
COMPLETE generation with exactly one distinct standalone `خيار_ب`; everything else → proceed), so the
worst realistic failure is a *missed* warning the human still catches. Findings addressed:

- **F1 (MED, robustness, FIXED):** the model's OUTPUT was parsed raw, so a `خيار_ب` decorated with a
  bidi/format mark (RLM/LRM/ALM, `Cf`) or non-ASCII punctuation (؟ … quotes) collapsed to UNKNOWN and
  the warning never fired. `_standalone_markers` now NFC-normalises + `strip_invisible`s + widens the
  trim on each output line, mirroring how the input is already sanitised. Regression-tested.
- **F2/F4 (MED/LOW, doc-honesty, ADDRESSED):** the verdict is model free-text over an injectable model
  — a crafted paste can force/suppress it, a padded paste exhausts the budget to UNKNOWN. Stated
  plainly in the module docstring + here; the containment is that the flag is non-blocking, never
  scores, and must never be escalated into an action. A clean-set number is not an adversarial guarantee.
- **F5 (LOW, SIMPLIFIED):** dropped the fake `.v2` suffix (above).
- **F6 (LOW, MEASURED):** the earlier "a borderline verdict flips on a reused prefix" premise was
  unmeasured (and ADR-0022 §10 measured the opposite for scoring). Re-measured here: on this model the
  verdict is stable with `cache_prompt` True or False. `cache_prompt=False` is kept for the honest
  reason — the verdict is then a function of the INPUT ALONE (history-independent INV-6 by construction),
  at no measured quality cost — not because it flips.
- **F3 (LOW, accepted):** a stray standalone marker mid-reasoning could yield a false (overridable)
  warning; measured to stay on the last line, fail-safe, left as-is.
- **F7 (LOW, noted):** the COMPLETE mapping depends on llama-server's `stop_type` string (pinned by a
  contract test); a server upgrade that dropped it would turn every verdict UNKNOWN — fail-safe (the
  guard silently no-ops, never a false verdict).

## Consequences

- Both assists are now reliable on the measured sets and honest under uncertainty (UNKNOWN → proceed).
- Still an **assist**, never a block (INV-8); still **fail-open** on model error. The JD classifier is
  specifically CV-vs-JD — its warning copy must say "looks like a CV", not a general "not a JD".
- **Overfitting caveat (Codex):** ~30 self-authored bilingual cases are prompt-development evidence,
  not release evidence. The eval must be re-run on the founder's labelled Gulf CVs (kept OUT of
  committed fixtures — PII, R-TEST-3) before any strong quality claim.
- Escalation path if external eval finds residual serialization errors: a two-pass reason→GBNF-label
  classify (grammar is optional for warnings — "scoring is the only grammar user" is not dogma).

## Invariants

- **INV-6** — classify calls are seeded + `cache_prompt=False`; determinism validated per-input.
- **INV-8** — never blocks; UNKNOWN proceeds; the human reviews every criterion on screen.
- **INV-4** — a non-COMPLETE (cut/looping) generation is UNKNOWN, never read as a confident verdict.
- **INV-7 / INV-9** — the pasted text is sanitised + fenced before the prompt; an abstract marker
  planted in the paste is not a standalone verdict line unless the model itself emits it.
- **R-PII-1** — only the verdict token + a COMPLETE bool are logged, never the pasted content.
