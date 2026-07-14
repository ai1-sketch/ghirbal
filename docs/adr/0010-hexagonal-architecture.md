# 0010 — Hexagonal (ports & adapters) architecture
- Status: Accepted
- Date: 2026-07-13

## Context
The founder's top goal is a codebase that stays coherent and easy to modify/extend for years, built by a solo dev with AI assistants. Everything volatile in Ghirbal is external (the model, parsers, OCR, DB, report formats) and — being offline — can't be hotfixed.

## Decision
Adopt **Hexagonal (ports & adapters)** with a **pure functional core**: `domain` (pure, stdlib only) ← `application` (use-cases + ports) ← `adapters` (all I/O), wired in a single `bootstrap/` composition root. Enforced mechanically by `import-linter` in CI. Full details and the rest of the engineering rules live in [`../../CODING_STANDARDS.md`](../../CODING_STANDARDS.md).

## Alternatives considered
- **Layered MVC / a FastAPI-centric structure** — lets framework and vendor types leak into business logic, which rots an offline, swappable app. Rejected.
- **A plugin framework from day one** — premature; a static adapter registry is simpler and safer until a real external ecosystem exists.

## Consequences
- Model/parser/exporter backends are swappable via config, not code edits.
- The scoring core is pure → deterministic, unit-testable, and protected from a dead dependency (e.g., replacing PyMuPDF).
- Requires discipline: narrow ports, contract tests per port, no vendor imports in the core.
