# 0017 — Results view: 3 bands, on-demand evidence, client-side full-roster export
- Status: Accepted
- Date: 2026-07-14

## Context
Phase 2 shipped the batch roster as a flat list that re-fetched each scorecard to draw one compact row (the N+1,
resolved in S1 / ADR-0016). Phase 3 turns the roster into a **drop-and-read** surface: the recruiter scans, sees who is
a strong fit / needs a look / is missing a mandatory requirement, opens the evidence for anyone, and exports the **full**
roster — never a shortlist that erases the rest (INV-5). Designed by the team (3 angles) + a lead-architect synthesis.

## Decision
**One pure classifier, three visible sections, evidence on demand, export client-side.**

1. **Band ladder (`classify_band`, one pure function, application layer).** `must_have_gap` implies `needs_review` in
   the domain, so bands are a **priority ladder** — first match wins, every candidate lands in exactly one band:
   `error → UNREADABLE · must_have_gap → MUST_HAVE_GAP · needs_review → NEEDS_REVIEW · else → NO_GAP`.
   The last band is a neutral, factual label ("no mandatory gap", 013) — never "strong": a 0.1%
   fit is not a strong match, and the band states what is true, not how good it is (evidence-first).
   Exposed as `BatchItemOut.band`; the client never re-derives it (no JS/Py drift, R-CODE-9). The UI renders **3
   sections** — نقص إلزامي → بحاجة مراجعة → بلا نقص إلزاميّ — with UNREADABLE shown **inside** needs-review under a distinct
   chip (a fail-closed state, INV-4; never hidden, INV-5). Empty sections still render with a count of 0 (honesty).

2. **Evidence on demand (S3).** The roster shows the filename + code-computed % only. Clicking a row **lazily** fetches
   `GET /scorecard/{id}` ONCE and renders per-requirement verdicts + the applicant's own anchored quotes (INV-3), via
   `textContent` — never `innerHTML`, never a model-fabricated quote. One fetch per row a human opens, never N+1.

3. **Full-roster export (S4), client-side.** The client already holds the finished roster; it serializes the **same**
   `items` array to a UTF-8-BOM CSV via a `Blob` + `<a download>` — no endpoint, no network (INV-1), no race with the
   non-durable job tracker. Columns: `filename, cv_id, band, percent, needs_review, must_have_gap, error`. Guarantees
   every candidate is a row (`rows == items.length`, surfaced as "صُدِّرت N من N") — structurally forbids "export only
   rejected" (INV-5). CSV-injection-safe: any cell opening with `= + - @` / TAB / CR is prefixed with `'` (filenames are
   attacker-influenced, INV-7). `percent` blank on null/error, never 0 (INV-4). Export offered only on a completed job.

## Consequences
- The band logic has ONE home; the roster, the export, and any future server consumer read the same `band`.
- No server export route, no bulk endpoint, no durable jobs (R-CODE-9) — the offline promise (INV-1) is kept trivially.
- Binary (PDF/DOCX) upload is a separate slice with its own ADR + hard red-team (deferred — Phase 3.5, S6).
