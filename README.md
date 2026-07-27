# غِربال — Ghirbal

**مساعد مراجعة سير ذاتية، محلي ومفتوح المصدر.** *يقرأ أولًا · القرار لك دائمًا.*

Created and maintained by **Ali Odeh**.

Ghirbal reads every CV against a job description **on your own machine** — nothing leaves the device — judges each requirement **with evidence anchored to the CV text**, and shows a transparent **requirement-coverage %**. It is **decision-support**: a human always makes the final call. Free, open-source (AGPL-3.0), offline, Arabic + English.

> **Status: Built and running, pre-release.** The full pipeline works end-to-end on a real local model — ingest (text/PDF/DOCX) → evidence-anchored judgment → code-computed coverage % → an RTL review UI. Not yet packaged for non-technical users, and the quality gates still want labeled Gulf CVs. **Runs on Windows today** — the app is pure Python, but the bundled `llama.cpp` builds and the process supervision are Windows-specific. See [`docs/STATE.md`](docs/STATE.md) for exactly where we are and what's next, and [`docs/RUNBOOK.md`](docs/RUNBOOK.md) to run it.

## What it does
- Analyze each CV against a job description → evidence-backed coverage %.
- Generate job descriptions *(later)*.
- Screen a whole batch of CVs in one run → a review roster that groups candidates into bands so you see which need a closer look.
- Everything runs locally via a small model (Gemma 4 E2B); open the app in your browser at `localhost`.

## The promises (never broken)
- **Nothing leaves your device.** No cloud, no APIs, no telemetry.
- **The number is computed, not guessed.** Scores come from evidence, in code — never invented by the model.
- **Never auto-rejects.** The tool assists; the human decides.

## Documentation map
| File | Purpose |
|---|---|
| [`docs/PROJECT.md`](docs/PROJECT.md) | The concept, identity, promises, and what we will **not** build. |
| [`docs/STATE.md`](docs/STATE.md) | Current state + the next steps (the resume point). |
| [`docs/adr/`](docs/adr/) | Why every major decision was made (decision log). |
| [`CODING_STANDARDS.md`](CODING_STANDARDS.md) | The engineering constitution (how we build). |
| [`AGENTS.md`](AGENTS.md) · [`CLAUDE.md`](CLAUDE.md) | Rules AI coding agents read first. |
| [`docs/DOCUMENTATION_STANDARDS.md`](docs/DOCUMENTATION_STANDARDS.md) | Rules that govern the docs themselves. |

## License
AGPL-3.0. Free to use and modify; modifications and network/deployed use must share source.
