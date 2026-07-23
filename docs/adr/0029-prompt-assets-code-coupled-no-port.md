# 0029 — Prompt assets are code-coupled packaged constants — deliberately no prompt port

- Status: Accepted
- Date: 2026-07-23

## Context

R-ARCH-11 reads: rubrics, prompts, and scorecard schemas are versioned data assets in `resources/`,
"loaded through a port — not code". An external deep review took that literally and demanded a
prompt PORT: swappable prompt packs, loaded and injected at bootstrap time like any other adapter.

What the code actually does: the four prompt assets under `src/ghirbal/resources/prompts/`
(`judge.v2.txt`, `extract.v1.txt`, `classify_input.txt`, `classify_criteria.txt`) are read at
MODULE-IMPORT time by their application-layer use-case modules (`scoring_prompt.py`,
`suggest_requirements.py`, `classify_criteria.py`) via `importlib.resources` — no port, nothing
wired in `bootstrap/`. A missing or corrupt asset is an untyped `FileNotFoundError` /
`UnicodeDecodeError` the moment the server process imports the use-case — before any request.

So the constitution and the code contradicted each other, and both readings were alive: the review
cited the rule, the code cited its own comments. This ADR resolves the contradiction by decision.

## Decision

**Prompt assets are code-coupled packaged constants.** They load at import time from
`resources/prompts/` ONLY, by the module that owns their parsing contract, and a broken install
fails fast with the raw untyped exception — accepted, because it is pre-request, loud, and
unrecoverable by the application anyway. There is deliberately NO prompt port and NO swappable
prompt pack.

A prompt here is not standalone data — it is HALF OF A CONTRACT whose other half is code, and three
of the project's protections are anchored on exactly that coupling (all three verified at decision
time):

1. **The INV-2 guard's soundness assumes this layout.** `scripts/check_no_score_prompts.py`
   documents its SCOPE ASSUMPTION: the lexical no-score-language scan is sound only while EVERY
   model-facing instruction string lives in `resources/prompts/`. A port that loads packs from
   anywhere else is scanned zero times and stays green — the port would silently void the guard.
2. **INV-6 provenance is a content hash of the packaged asset.** `PROMPT_VERSION` in
   `scoring_prompt.py` binds a regime number to a SHA-256 of the packaged template, so a scorecard
   can never claim comparability across a materially different prompt. A swapped pack breaks that
   chain: the stamp would hash whatever was loaded, and "same version" would stop meaning "same
   packaged, guard-scanned, test-pinned prompt".
3. **The code↔asset contracts are pinned against the PACKAGED files.** The `خيار` abstract markers
   (ADR-0023), the `MUST:`/`NICE:` line protocol, the `<<<…>>>` fences and stop strings, and the
   placeholder-exactly-once pins are unit tests that read the packaged assets
   (`tests/unit/test_scoring_prompt.py` and siblings). Swap the pack and the suite proves
   properties of a file the model never sees.

A port would therefore not decouple anything: to be sound it must carry a re-scoped guard, a
pack-hash provenance scheme, and per-pack contract tests — infrastructure for a capability with
zero occurrences today (one model, one prompt wording, ADR-0003). That is the premature plugin
framework R-ARCH-5 forbids and the pre-3rd-repetition abstraction R-CODE-9 forbids.

**The flip trigger, stated now:** a SECOND real prompt pack — a second model needing differently
worded prompts, or a localized prompt pack — is the repetition that flips this decision. The port
then arrives WITH its three companions (guard re-scope, per-pack provenance, per-pack contract
tests) in one change, sized by a real second user of the seam instead of a guessed one.

R-ARCH-11's letter is narrowed accordingly: its port clause keeps full force for RUBRIC packs
(recruiter-authored data, already behind `RubricProvider`) and scorecard schemas; for prompts it is
resolved by this ADR. The import-time read stays within R-ARCH-3's spirit ("no I/O at import
time"): reading a resource packaged inside the application's own distribution is constant
initialization — it cannot block on the network, a device, or user state.

## Alternatives considered

- **A `PromptProvider` port with bootstrap-loaded swappable packs** (the review's demand) —
  rejected: voids the INV-2 guard's scope assumption, breaks the INV-6 provenance hash, and un-pins
  the code↔asset contract tests (the three measured facts above); rebuilding all three buys no
  capability anyone needs today (R-ARCH-5, R-CODE-9).
- **Bootstrap-time load of the same packaged assets, injected into the use-cases** (a port without
  swapping) — rejected: the same crash class moves a few frames later in the same startup, every
  use-case signature widens to thread templates through, and nothing observable changes. Ceremony,
  not a seam.
- **Wrap the import-time read in a typed Ghirbal error** — rejected: a missing or undecodable
  packaged asset means the install itself is broken; no caller can recover, so a typed wrapper
  would only re-raise with a prettier name, and the raw exception already names the file and the
  reason — exactly what an operator reinstalling needs. (INV-4 governs silent request-time scores;
  a loud pre-request startup crash is its ally, not its violation.)

## Consequences

- The guard, the provenance hash, and the contract-test pins stay sound with no extra machinery —
  their shared assumption (packaged prompts only) is now a recorded decision, not an accident.
- A broken install crashes the server at startup with an untyped `FileNotFoundError` /
  `UnicodeDecodeError`. Accepted and deliberate — but it is a raw traceback, not a friendly typed
  error, and this ADR is where that trade is recorded.
- Changing prompt wording means editing the packaged asset: the scoring prompt re-stamps
  `PROMPT_VERSION` automatically; the classify assists are edited in place, unversioned (red-team
  F5). There is no runtime knob — which is the point.
- The real residue the review surfaced is closed with this ADR: `judge.v2.txt` already had a
  placeholder-exactly-once pin; the other three assets now have the same pin (`{{JOB_TEXT}}` and
  `{{INPUT_TEXT}}` in `tests/unit/test_suggest_requirements.py`; `{{CRITERIA_TEXT}}` in
  `tests/unit/test_classify_criteria.py`). A reworded asset that loses its placeholder now fails
  CI, instead of failing at request time as a bare `ValueError` from `str.split` (placeholder
  dropped) or silently leaking the literal placeholder into the prompt (placeholder duplicated).
- R-ARCH-11's prompt clause and this ADR must be read together; the constitution's text should gain
  a pointer to this ADR in its next edit (DOC-2).
