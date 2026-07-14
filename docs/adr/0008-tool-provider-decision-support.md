# 0008 — Tool-provider philosophy; decision-support
- Status: Accepted
- Date: 2026-07-13

## Context
Reviewers pressed a real tension: ranking candidates is functionally consequential (the tail effectively gets rejected), even though a human clicks the button. The project must take an explicit stance.

## Decision
Ghirbal is a **tool provider**, and the human is responsible for *use*. We ship the best possible tool **plus best-practice defaults and warnings**, but where a recruiter draws the line, and the quality of the JD they write, are the **user's** responsibility. The tool is **decision-support**; it **never auto-rejects** (INV-5); and it applies good defaults not as a moral gate but as self-interest (protecting the user from an embarrassing mistake and the tool's reputation).

## Alternatives considered
- **Build a governed screening workflow that owns the outcome** — over-reaches for a free tool with a human in the loop. Rejected.
- **Drop total ranking entirely** — considered; instead we keep ranking but make review states visible and offer a fairness sample, and pair the number with its weakest link in the UI (R-CODE/UI).

## Consequences
- Clear liability posture for a free, as-is, open-source, human-in-the-loop tool.
- We still owe: best-practice warnings (e.g., flag a suspicious JD), human-approved rubric, visible review states, and a fairness sample.
- The default UI *is* the real ethics (number not the hero) — a design obligation, not a charter line.
