# 0014 — Evidence-first scoring prompt + per-request GBNF grammar
- Status: Accepted
- Date: 2026-07-14

## Context
`score_cv` had a placeholder prompt and — a live bug — passed **no grammar** to the model, so the whole
constraint was inert. We needed the real prompt + grammar that make the model emit exactly the JSON the parser
consumes, while enforcing the invariants at generation time, not just validating after.

## Decision
**The grammar is the hard constraint; the prompt only steers.** Every guarantee holds even if the prompt is ignored.

- **`build_grammar(rubric, blocks)`** emits a per-request GBNF that fixes **one JSON object per requirement, in
  rubric order**, with `requirement_id` frozen as a literal. The model's only choices are one of the 5 verdict
  literals and which of the CV's own `B1..BM` ids to cite. `requirement_id`, `verdict`, and `block-id` are all
  **closed literal alternations** — there is no character class, no free-string field, and no numeric terminal.
  So a score/percentage is **underivable** (INV-2 structural) and an anchor can only be a real block id (INV-3
  structural). Ids are embedded through a **two-layer escape**: `json.dumps(id, ensure_ascii=False)` then a GBNF
  escape (`\` then `"`), so a hostile id round-trips and cannot break out of its terminal (INV-7). Verdict literals
  are **derived from the `Verdict` enum** so the grammar can never drift. Edge cases: `N=0` → `{"requirements":[]}`;
  `M=0` → `blocks ::= "[]"` with no `block-id` rule (an empty alternation is invalid GBNF).
- **`build_prompt(rubric, blocks)`** assembles a **static, versioned asset** (`resources/prompts/judge.v1.txt` — superseded by `judge.v2.txt` in ADR-0022,
  scanned by the INV-2 guard) with untrusted CV/requirement text stripped of invisibles, newline-flattened, and its
  `<<<` fences neutralized, injected by **splitting the trusted template** (never scanning the data) between
  `<<< >>>` markers. Bilingual AR+EN; verdict tokens stay the English enum strings.
- `max_tokens` is sized to the grammar's worst-case output so a full answer never truncates (the `512` default
  would have). `PROMPT_VERSION` → `"2"` stamps provenance (INV-6).

This was designed and adversarially verified by three model families (a 10-agent Claude workflow with a 5-lens
verify pass — all HOLDS; Fable 5; Codex ran out of budget mid-research and contributed nothing usable).

## Alternatives considered
- **Coupled verdict+anchor** (grammar forces a citation when the verdict is positive) — rejected: it makes the model
  fabricate a citation to satisfy the grammar. Decoupled + the existing `_resolve` downgrade (positive-without-anchor
  → `unassessable`) is honest and simpler. Kept as an optional golden-set A/B.
- **`ensure_ascii=True`** (Arabic ids as `\uXXXX`) — rejected: bloats tokens; llama.cpp GBNF accepts raw UTF-8.
- **Bounded `{0,M-1}` anchor repetition** — the unbounded `*` is universally valid GBNF; truncation fails closed.

## Consequences
- The structural constraint is now **live** (grammar is actually passed). INV-2/3/7 hold regardless of prompt injection.
- The model's only remaining freedom is a *valid-but-wrong* verdict or an irrelevant real anchor — not grammar-solvable;
  it must be **measured** on the golden set (per-verdict confusion, anchor precision, `unassessable`-rate ceiling).
- **Anchor precision is now implemented** (was deferred to this harness): `tests/golden/metrics.py::anchor_precision`
  weighs each supported/partial verdict against the block-ids that GENUINELY support the requirement and exposes a rate;
  `tests/golden/test_golden.py` hard-gates it at `1.0` (`_MIN_ANCHOR_PRECISION`), alongside the `false_supported` zero
  gate. This is the ONE evidence-quality failure the grammar cannot prevent — a real-but-irrelevant anchor, i.e. the
  ADR-0022 founder bug ("AI Developer" supported by the candidate's NAME block) — so it is measured, not assumed.
- **Corpus is a placeholder (honest power).** The golden set is 3 synthetic cases (~5 verdict pairs, 2 anchor
  observations): it pins GROSS regressions (a decision flip, a false-supported, a false anchor) and proves the
  harness+metrics run, but has near-zero statistical power for small quality drifts and measures nothing per-language.
  It is a stand-in for the versioned, human-labelled bilingual Gulf CV set R-TEST-5 requires; labelled CVs drop into the
  same `GoldenCase` shape and the anchor metric then measures evidence quality, not merely the verdict. Still pending:
  real labelled volume, plus the per-language / latency / memory metrics R-TEST-5 also names.
- **Deliberately deferred:** evidence-free `contradicted` still survives (only positive verdicts downgrade). Tightening
  `_resolve` to require an anchor for `contradicted` too changes current behavior and is left as a conscious follow-up.
