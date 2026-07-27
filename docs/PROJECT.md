# Ghirbal — Concept & Identity

The single home for *what Ghirbal is and why it exists*. How we build it → [`CODING_STANDARDS.md`](../CODING_STANDARDS.md). Why each choice was made → [`adr/`](adr/). Where we are now → [`STATE.md`](STATE.md).

## Identity
- **Name:** غِربال / **Ghirbal** (the sieve — it sifts, and *"the sun cannot be hidden with a sieve"*: transparency). The name is in the **candidate's voice** while the product serves the **recruiter** — the assistant that carries every applicant's claim to the recruiter's eye.
- **Creator & lead maintainer:** **Ali Odeh**.
- **Tagline:** «يقرأ أولًا · القرار لك دائمًا» — *Reads first · the decision is always yours.*
- **Brand color:** warm amber (light through the sieve).

## The one-line promise
> Every CV is read with evidence, and nothing leaves your device.

## The problem
A single recruiter facing hundreds of CVs skims each in seconds and misses good people — and Gulf CVs carry sensitive data (passports, salaries, photos) that no one wants to upload to a foreign cloud. Ghirbal solves both at once.

## What it is
A **free, open-source (AGPL-3.0)**, fully **local & offline** tool. It runs as a **local web app**: a small local server on the user's own machine, opened in a browser at `localhost`. A small local LLM (**Gemma 4 E2B**) reads each CV. **Single-device** — no cloud, no company server, no multi-user; the data and the model never leave the machine.

## Core principle
**Decision-support only.** The human always makes the final hiring decision. Ghirbal organizes what a CV *says*, with traceable evidence — it never verifies a person and **never auto-rejects**.

## How scoring works (the heart)
For each job-description requirement, the model returns a verdict in five states — `supported | partial | unsupported | contradicted | unassessable` — **with evidence anchored to a specific block of the CV text** (never a regenerated quote). The **code** then computes a transparent **requirement-coverage %** (e.g. "4 of 5 = 80%"). The model never emits a number. If a CV can't be read reliably, it goes to **review** — never a silent score.

## Features
**v1 (first):** analyze each CV vs a JD (evidence + coverage %); a no-JD qualitative profile (no %); compare up to 10 CVs on stored analyses; a background queue for large batches.
**Later:** job-description generation; **Candidate Mode** (a job-seeker runs the same engine on their own CV vs a posting and sees exactly what a screener sees).

## Inputs
**PDF and DOCX only.** Scanned/image PDFs are read directly by Gemma 4's vision, flagged "scanned = lower accuracy", processed in the background, and always shown for review — never silently ranked low.

## The soul
- **Candidate dignity:** never a silent auto-reject; a "fairness sample" surfaces a few bottom-of-list CVs each batch so the tool's reliability can be trusted.
- **Data sovereignty:** the strongest promise — nothing leaves the building.
- **A cause, not just a tool:** transparency and candidate dignity.

## What Ghirbal will NOT build *(a spec, enforced by the code — see INV-5)*
- No headless / batch **auto-reject** mode.
- No "export only the rejected candidates".
- No automated rejection emails.
- No telemetry, no cloud upload, no phone-home — ever.
- No bare model-invented score with no evidence.

## Market & philosophy
Gulf / UAE, Arabic-first. Ghirbal is a **tool provider**: it ships the best possible tool plus best-practice warnings, but responsibility for *use* (where a recruiter draws the line, the quality of the JD) rests with the user. It is not a business and not for sale — success is **adoption**, not revenue.
