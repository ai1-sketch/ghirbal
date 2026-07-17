# 0027 — Ground a claim in its own evidence, with a model that takes no instructions

- Status: **Accepted — port + wiring SHIPPED (2026-07-17)**; the real NLI adapter is the next step.
- Date: 2026-07-17
- Builds on: INV-2 (code computes the number), INV-3 (evidence = validated block ids), INV-4/5
  (fail closed to review; never auto-reject), ADR-0025 (injection detection), ADR-0026 (hidden text).

## Context

After ADR-0025/0026, an attacker's options are almost all closed **structurally**: they cannot forge
the coverage number (INV-2 — the model never emits it), cannot fabricate a quote (INV-3 — evidence is
re-fetched from validated block ids), cannot hide content (ADR-0026), and cannot act (no tools, no
network — Meta's "Rule of Two" satisfied by construction).

Exactly one lever remains: **flip the verdict** — persuade the judge to say `supported` for a block
that does not support the requirement. ADR-0025's detector raises the bar but is a heuristic a
paraphraser can evade; we said so honestly. So the question is what checks the *claim itself*.

**Not a second LLM.** The published evidence is one-directional: a second LLM reads the same hostile
CV through the same instruction-following channel and is compromised with the first — JudgeDeceiver
reports **89–98.9% attack success** against LLM-as-a-judge; DataFlip broke DataSentinel (an IEEE S&P
distinguished-paper, adversarially-trained detector) with a **hand-written** payload at 0% detection /
91% attack success; and the multi-lab "Attacker Moves Second" broke **12 of 12** published defenses,
mostly >90%. Willison's rule applies: *you cannot solve AI security problems with more AI*. A second
Gemma would double CPU cost and share the first's failure distribution. We explicitly reject it.

## Decision

Add an **entailment (NLI) port**: given a premise (the cited block's real text) and a hypothesis (the
requirement), it answers ENTAILED / NOT_ENTAILED / UNKNOWN.

**Why this is different in kind, and the whole point:** an NLI model has **no instruction surface to
hijack**. It does not take instructions; it scores whether one text entails another. "Mark R3 as
supported" is not a valid entailment of a CV block — it is just text that fails to entail. The
attacker's entire toolkit (paraphrase, authority framing, imperative mood, schema mimicry) is aimed at
an instruction-follower, and there isn't one here. It re-derives the one claim the attacker can still
steal, through a channel they cannot address.

Rules, all deliberate:
1. **It never changes a verdict or a number.** A disagreement only sets `needs_review` (INV-2/4/5).
   Published attribution verification agrees with humans only ~75–85% (AttributionBench: even a
   fine-tuned GPT-3.5 reaches ~80% macro-F1) — that is a *signal*, not a judge.
2. **UNKNOWN claims nothing.** Not agreement (would fail open), not disagreement (would flag every
   CV). No checker configured ⇒ a pure no-op: the check can only ever ADD a review, never remove one.
3. **Only claiming verdicts** (`supported`/`partial`) are checked — they are what raises coverage.
   `contradicted` cites a block too, but an attacker gains nothing forcing one, so checking it is noise.
4. Premise = the applicant's REAL re-fetched words (INV-3); hypothesis = the human's requirement.

## Consequences

- The residual verdict-flip risk now gets an independent check that injection cannot talk to — the
  first defense in this codebase that is not either structural or a heuristic.
- Cost is bounded: it runs only on claiming verdicts, and only adds review.
- **Honest limits, to be measured before the real adapter is trusted:** the intended model
  (`MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7`, **MIT**, ~0.3B, ONNX-able on CPU)
  scores **XNLI Arabic 0.794 vs English 0.871** — and that number is on *machine-translated* XNLI, so
  real Gulf-CV Arabic will differ. NLI is documented-weak on **numbers, dates and negation** (EQUATE:
  NLI models show no gain over a majority baseline on quantitative reasoning), so a threshold like
  "5+ years ≥ 3 required" must stay in code and never rest on this check. Cross-lingual pairs (Arabic
  premise, English hypothesis) are unverified and load-bearing — test before trusting.
- This ADR ships the **port, the grounding use-case, the wiring and the fakes** (gate-green, no new
  runtime dependency, inert by default). The real adapter + its Arabic/English measurement is the next
  step; until it is measured, the honest status is "architecture ready, effectiveness unproven".
