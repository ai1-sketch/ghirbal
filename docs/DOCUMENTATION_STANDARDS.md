# Ghirbal — Documentation Standards

Rules that govern the documentation itself, so the whole project stays self-describing and never drifts. Cite `DOC-*` rule IDs when you touch docs. These rules are subordinate to `CODING_STANDARDS.md` and follow the same spirit (one responsibility per file, no drift, "why" survives).

---

## 1. The three laws

- **DOC-1 — Single Source of Truth (SSOT).** Every fact has **exactly one home** (see the map in §2). Every other place **links** to it — never copies it. Duplication is a future contradiction; if you feel the urge to paste, link instead.
- **DOC-2 — Docs are code.** Docs live in the repo, are versioned in git, and change through the **same PR** as the code that makes them true or false. A PR that changes behavior, a rule, a command, or a decision **must** update the affected doc in the same PR — an out-of-date doc is a bug, not a cosmetic issue.
- **DOC-3 — Thin files point; canonical files hold.** `CLAUDE.md` imports `AGENTS.md`; `AGENTS.md` points to `CODING_STANDARDS.md`; module READMEs point to the constitution for global rules. A rule is written in **one** file and referenced everywhere else.

---

## 2. The document map — who owns what

Each file is the **only** home for its column-2 topic. If information doesn't fit any owner, it probably belongs in a new ADR.

| File | It is the SINGLE HOME for… | It must NEVER contain |
|---|---|---|
| `README.md` (root) | The public front door: one-paragraph what-it-is, install/run, and **links** to everything below. | Rules, decisions, or detailed status (link to them). |
| `docs/PROJECT.md` | The **concept & identity**: vision, what Ghirbal is, the promises, and the **"what we will NOT build"** list. The stable "what & why we exist". | How-to-build detail, transient status, engineering rules. |
| `docs/STATE.md` | The **current state**: phase, what's done, what's in progress, the next 1–3 steps, open questions. The **resume point**. | Anything permanent (that goes to PROJECT/ADR/constitution). |
| `docs/adr/NNNN-*.md` | **One decision each** and its "why" (chosen over which alternatives). The **Decision & Alternatives are immutable once Accepted**; dated, clearly-headed amendment appendices (measurements, corrections, status, supersession pointers) are allowed below them. | More than one decision; a silent rewrite of the Decision/Alternatives (reverse it with a superseding ADR instead). |
| `CODING_STANDARDS.md` (root) | The **engineering constitution**: product invariants (`INV-*`) + engineering rules (`R-*`, `H-*`). | Concept/vision, transient status, per-decision rationale (link to the ADR). |
| `docs/DOCUMENTATION_STANDARDS.md` | The rules **about docs** (this file). | Product or engineering rules. |
| `AGENTS.md` (root) | The **concise agent brief** — session-start operating rules for AI agents; a distilled pointer to the constitution. | Full rule text (point to `CODING_STANDARDS.md` instead). |
| `CLAUDE.md` (root) | **Nothing** — a pure pointer that imports `AGENTS.md`. | Any rule content at all. |
| `docs/DEBT.md` | The **tech-debt ledger** (each item: owner + trigger to fix). | Debt with no owner or trigger. |
| `docs/threat-model.md`, `compatibility.md`, `data-lifecycle.md`, `release-process.md` | Their one narrow subject (security surface, supported hardware/OS, PII lifecycle, release steps). | Overlap with each other or with the constitution. |
| `<package>/README.md` | That package's **responsibility + public interface** only. | Global rules; other packages' concerns. |

> The map itself is SSOT for "where does X live?". If two files start to overlap, that is a bug — split them so each owns its topic.
>
> **Not yet created** (pre-release targets, mirroring `CODING_STANDARDS.md` Part X): `DEBT.md`, `threat-model.md`, `compatibility.md`, `release-process.md`. The rows above define their home for when they land; until then, deliberate debt is tracked inline as `[DEBT]` annotations beside the code (e.g. `CODING_STANDARDS.md` R-RUN-1) and in the ADR/plan appendices.

---

## 3. Naming & location

- **DOC-4** — All docs are **Markdown**. The four "constitutional" files live at the repo **root** (`README.md`, `CLAUDE.md`, `AGENTS.md`, `CODING_STANDARDS.md`); everything else lives under `docs/`.
- **DOC-5** — Root constitutional files are `UPPERCASE.md` by convention; the standing operational docs directly under `docs/` (`STATE.md`, `PROJECT.md`, `RUNBOOK.md`, `SHIFT-LOG.md`, `SSOT-AUDIT.md`, the plan docs, and this file) follow the **same `UPPERCASE.md` convention** by established practice. **ADRs** are the exception: `docs/adr/NNNN-kebab-title.md` with **zero-padded, sequential, never-reused** IDs (`0001`, `0002`, …).
- **DOC-6** — **One topic per file.** A doc that grows past ~400 lines or starts covering a second topic **splits** — same rule as code. Long reference tables are the only exception, and they get their own file.

---

## 4. Update triggers — the discipline that keeps docs alive

| When this happens… | Do this (same day / same PR) |
|---|---|
| A significant or irreversible **decision** is made | Add a new **ADR** (`docs/adr/NNNN-…`) — before or with the implementing PR. |
| You finish a work session or hit a milestone | Update **`STATE.md`** (what changed, what's next, open questions). |
| A **rule** changes | Edit **`CODING_STANDARDS.md`**, and **`AGENTS.md`** too if it's session-critical. Never change a rule in only one of them. |
| The **concept / scope / identity** changes (rare) | Update **`PROJECT.md`** — this is a big deal; usually pair it with an ADR. |
| A PR changes **behavior, an interface, or a command** | Update the affected doc **in the same PR** (DOC-2). |
| You take on **deliberate debt** | Add a `[DEBT]` annotation beside the code (and a **`DEBT.md`** entry once that ledger exists — see §2). |
| A decision is **reversed** | Write a **new ADR** that supersedes the old one; mark the old one `Superseded by NNNN`. Never edit an accepted ADR's decision. |

---

## 5. Templates

**ADR** (`docs/adr/NNNN-title.md`):
```
# NNNN — <Short decision title>
- Status: Proposed | Accepted | Superseded by ADR-XXXX
- Date: YYYY-MM-DD

## Context
<the forces / problem that made a decision necessary>

## Decision
<what we chose, stated plainly>

## Alternatives considered
<option B — why rejected; option C — why rejected>

## Consequences
<what this makes easy, what it makes hard, what it commits us to>
```
The **Decision & Alternatives are immutable once Accepted** — to change your mind, write a new ADR that supersedes it. Below them, dated and clearly-headed amendment appendices (measurements, corrections, status, supersession pointers) are allowed and welcome. This immutable trail is the core anti-forgetting mechanism.

**STATE.md** (kept short — the 5-minute catch-up):
```
# Ghirbal — Current State
_Last updated: YYYY-MM-DD_

## Phase
<e.g. Foundations complete → starting core scaffolding>

## Done
- <bullets>

## In progress
- <bullets>

## Next (1–3 steps)
1. <the very next action>

## Open questions / blockers
- <bullets>

## Resume in 5 minutes
<the one paragraph a returning human or a fresh AI reads to catch up, with links to PROJECT.md, CODING_STANDARDS.md, and the latest ADRs>
```

---

## 6. Maintenance & honesty

- **DOC-7 — No stale docs, ever.** If a doc contradicts the code, the doc is a bug: fix it or delete it. A wrong doc is worse than no doc — it teaches lies. Deleting an obsolete doc is a valid, welcome change.
- **DOC-8 — Write for the tired-future-you and the newcomer** (mirrors `H-1`): plain, scannable, explains **why** not just **what**; no jargon without a one-line gloss; no documenting the obvious or restating code.
- **DOC-9 — The "stranger's hour" test** (mirrors `H-9`): periodically, give a fresh, memory-less AI only `README.md` + `AGENTS.md` and ask for a small change. Wherever it gets lost, fix the docs — not the session.
- **DOC-10 — Language:** internal engineering docs and rules are in **English** (contributors, tooling, AI). User-facing copy is **localized (AR + EN)**. Decide per file and be consistent; never mix mid-document.
- **DOC-11 — CI doc checks are a PRE-RELEASE TARGET, not yet wired.** The intended lightweight gate — markdownlint, a **broken internal-link check that fails the build**, and an ADR-filename-format check (with `STATE.md` staleness a soft warning, never a gate) — is **not in CI today**: `.github/workflows/ci.yml` runs only lint, types, the guard scripts, and the Python/JS tests. Until it lands, internal links and ADR filenames are checked by review, not by machine — do not assume a broken link would fail the build. Wire these into the `fast-checks` job before the public release (a stdlib link-checker fits the existing `scripts/check_*.py` custom-guard pattern).

---

*Ghirbal — يقرأ أولًا. القرار لك دائمًا.*
