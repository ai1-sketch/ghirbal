# 0027 — Ground a claim in its own evidence, with a model that takes no instructions

- Status: **Accepted — shipped and measured (2026-07-17).**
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
- **What it really buys, stated precisely:** it does not make lying impossible. It reduces injection
  to *plain lying*. To pass the check an applicant must write text that genuinely entails the
  requirement — i.e. claim the qualification outright, in their own words, where the recruiter reads
  it as a quote next to the verdict. The attacker loses the ability to smuggle a verdict past a human
  and is left with a claim the human is already there to judge (INV-5). That is the honest ceiling,
  and it is the right one.
- Cost: 1.1 GB RAM + ~40 ms per claiming verdict, on CPU, loaded once at startup. It runs only on
  claiming verdicts and only adds review. Unconfigured ⇒ no-op, so nothing regresses without it.

## Measured (not quoted from a model card)

`MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7` (**MIT**, 0.3B), on a 59-pair Gulf-CV
set — real CV phrasing, Arabic + English + cross-lingual, plus our own injection corpus:

| build | hypothesis | accuracy | verdict |
|---|---|---|---|
| fp32 | bare phrase | 88.1% | — |
| **fp32** | **templated claim** | **89.8%** | **shipped** |
| int8 (`model_quantized.onnx`) | templated claim | 57.6% | **rejected** |

Three findings, each of which changed the code:

1. **int8 is unusable** — and dangerously so. The obvious choice for an offline app (339 MB vs
   1.1 GB, sitting in the same repo) collapses to "neutral" for everything: gold-supported claims
   fall from median P(entailment) 0.97 to 0.24, overlapping the ungrounded ones entirely. It scores
   a *perfect* 10/10 on injections — because it says "not entailed" to everything — while
   false-reviewing **71%** of genuine candidates at any threshold that catches attacks. A security
   number read without its precision twin would have shipped this.
2. **The template earns its keep by separation, not accuracy.** +1.7pp looks like noise; the real
   gain is ungrounded claims dropping from p90 0.32 → 0.05, which is what makes a threshold
   possible. Hence `_LOW = 0.10`: **93% of ungrounded claims caught for an 8% false-review rate.**
   Arabic requirements get an Arabic frame — an English frame around Arabic text scores worse.
3. **A digit-only quantity guard is an Arabic-fairness bug.** `\d` is Unicode-aware (it catches ٥
   and ۵) but Arabic spells the number as a word — **"خمس سنوات"** — the single most common Gulf
   rubric line. A digit-only guard sails past it and, because this model reads "eight years" vs
   "5 years" as *contradiction*, would have sent qualified Arabic applicants to review at a higher
   rate than English ones: a fairness failure wearing a security badge. The guard keys on the
   duration **unit** in both languages instead. Quantity comparison stays in code, where it is
   exact. Not gameable — the hypothesis is the human's rubric text, never the applicant's.

   *(Wave 3 correction.)* Two follow-on defects a re-audit found and fixed: the unit list omitted
   **سنين** (the ordinary Gulf plural of سنة) and **شهرين**, so a spelled-out Arabic duration still
   fell through to the model — the exact fairness gap this bullet claims to close; and the guard also
   carried a **bare `\d`**, which matched cert codes and versions (**"ISO 27001"**, "Java 17") and
   thereby silently *disabled* grounding for every numbered certification — where the model works
   fine, and the check is the whole defense. The guard now keys **only** on the duration unit
   (which already covers "5 years" / "خمس سنوات"), so numbered certs are grounding-checked again.

   *(Wave 3, second pass.)* The unit list still missed the **accusative and dual** Arabic
   forms ("عاماً", "عامان", "خبرة ١٢ عاماً"), so a spelled-out Arabic duration reached the model
   and was mis-read as a contradiction -- the same fairness gap. The hypothesis (the human's
   rubric) is now **normalized** (harakat stripped, via the shared `strip_arabic_decoration`)
   before the unit match, and the accusative/dual stems were added. A KNOWN, BOUNDED LIMIT,
   recorded honestly rather than hidden: **عام** ("year"/"general") and **أشهر**
   ("months"/"most famous") are polysemous, so a title like "مدير عام" over-*skips* grounding --
   it disables a supplementary check on that one line, never a verdict or number (INV-4), and
   **أشهر** is genuinely ambiguous without harakat, which a wordlist cannot resolve. The honest
   fix is a number-adjacency test (skip only when a quantity sits next to the unit); it is
   **deliberately deferred to its own measured change** rather than risk the mirror regression --
   a too-eager number-word list that fails to skip a real duration and false-reviews the candidate.

Remaining known weakness: "قدت فريقًا مكونًا من ستة مهندسين" → "خبرة في قيادة الفرق" reads as
*neutral* (led a team ⇒ leadership experience needs an inferential step). It costs a needless review,
never a missed attack — the failure direction we chose.

## The scorecard records the grounding REGIME — the founder's call, and why the naming is the fix

Two independent adversarial verifiers, each told to refute, reached **opposite** conclusions on
whether a scorecard should record that the check ran. Both arguments were strong, so it went to the
founder, who ruled: **record it — the regime, not the guarantee.** That framing is what resolves it.

**For (confirmed):** a scorecard from an install that never had the checker is byte-identical to one
the checker examined and passed — both `needs_review=false`. Rows are append-only and outlive the
config (the planned `.exe` is a real path to an unconfigured install), so "was this grounded?" would
be unanswerable for every stored row. CODING_STANDARDS' INV-6 says *compare only across matching
provenance*, and grounding is a config input that changes `needs_review` yet went unrecorded.

**Against (also confirmed, and the reason for the naming):** grounding moves neither the verdict nor
the number, so `scored` and `coverage` — the things INV-6 governs — are identical either way. And a
field called `grounding_checked=True` would **over-claim**: the check is per-requirement, so a
quantity-bearing line ("5+ years", "خمس سنوات" — the commonest Gulf rubric line) is *never* checked
even with grounding fully on, and any fault answers UNKNOWN. It would truthfully mean only "a session
existed" while *reading* as "this claim was verified" — the exact sin `ProvenanceTrust` exists to
prevent, and worse than the silence it replaces.

**Resolution:** `GroundingRegime` = `active | unavailable`, on `Provenance`, `SCHEMA_VERSION` → 3.
`active` states only that the check **was running and claims were put to it** — never that any claim
was proven; the enum's own docstring forbids that reading, and the UI does not surface it (the honest
per-CV signal remains `needs_review`, which grounding already feeds). Sourced from the checker
*object's* presence — an in-process fact, never a setting, so env cannot forge it, exactly as
`verified` is. A row written before the field existed reads `unavailable`: truthful, since that
install genuinely never ran the check. An unknown value is `CorruptScorecard`, never optimistically
upgraded.

**Follow-up (2026-07-22): completed.** The four remaining verdict-moving inputs named by INV-6 are
now stamped: model quantization and llama.cpp build from inference configuration, parser identity +
version from ParseResult, and the SHA-256 of the exact uploaded bytes at the extraction seam.
Provenance SCHEMA_VERSION is now 4 for comparability. The stored-JSON serde version remains 1:
old rows omit these additive fields and read them as unknown, preserving R-DATA-2 readability.

## Update (2026-07-22) — `GroundingRegime.DEGRADED` added; `ACTIVE` narrowed (GHIRBAL-008)

The two-state `active | unavailable` resolution above had a hole GHIRBAL-008 found: `onnx.check()`
caught **every** exception and returned `UNKNOWN` — identical to a legitimate low-confidence decline
(Decision rule 2). A broken NLI backend that errored on *every* claim therefore produced a clean,
hallucination-passing scorecard falsely stamped `grounding=active`: `active` silently tolerated a
check that never actually ran — the exact over-claim the regime naming exists to prevent (a stamp
that *reads* as "this claim was verified").

The fix separates a *failure* from an *abstention*. A distinct `Entailment.ERROR` outcome (returned
on the exception and overlong-hypothesis paths) is no longer collapsed into `UNKNOWN`: an errored
claiming verdict now forces `needs_review` (INV-4), while the high-volume low-confidence `UNKNOWN`
still adds nothing (the anti-flood policy of rule 2 is preserved). A third regime records the
difference on the scorecard:

- **`DEGRADED`** — checker wired and claims were put to it, but **at least one claiming verdict could
  not be checked** (the backend errored). Like the base check it can only ever ADD a review, never
  remove one (INV-4/5).
- **`ACTIVE` is narrowed** — it now states the checker was wired, every claiming verdict was put to
  it, **and none of those checks errored**. It no longer tolerates a failed check, so it can no
  longer lie over one. `UNKNOWN` abstentions are still allowed (they claim nothing, per rule 2).

No schema or serde bump: `DEGRADED` is a new value of the existing `grounding` field, so old stored
rows decode unchanged and `SCHEMA_VERSION` stays 4. An unknown value remains `CorruptScorecard`,
never optimistically upgraded — as the Resolution already requires. `GroundingRegime` is therefore
now `active | degraded | unavailable` (`src/ghirbal/domain/value_objects.py`); INV-4/6, ADR-0027.

## Guards

- `tests/contract/test_entailment_onnx.py` (`pytest -m entailment`) pins all of the above against
  the real model: injections in both languages, genuine matches, Arabic parity, the quantity
  refusal, and that the session is CPU-only.
- **INV-1 detail worth knowing:** `onnxruntime` advertises `AzureExecutionProvider` by default — a
  provider that would send CV text to a remote endpoint. The adapter names `["CPUExecutionProvider"]`
  explicitly and a test asserts it. Never inherit a provider default.
- `tests/api/test_entailment_wiring.py` proves the port is actually reached through `/analyze`, with
  a control that fails if the flag comes from anything else. Its CV is deliberately text ADR-0025
  does *not* catch: a blatant payload would be flagged upstream and the test would pass with the
  port unplugged.
