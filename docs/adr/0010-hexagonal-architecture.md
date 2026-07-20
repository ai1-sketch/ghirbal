# 0010 — Hexagonal (ports & adapters) architecture
- Status: Accepted
- Date: 2026-07-13

## Context
The founder's top goal is a codebase that stays coherent and easy to modify/extend for years, built by a solo dev with AI assistants. Everything volatile in Ghirbal is external (the model, parsers, OCR, DB, report formats) and — being offline — can't be hotfixed.

## Decision
Adopt **Hexagonal (ports & adapters)** with a **pure functional core**: `domain` (pure, stdlib only) ← `application` (use-cases + ports) ← `adapters` (all I/O), wired in a single `bootstrap/` composition root. Enforced mechanically in CI along two independent axes, neither sufficient alone: `import-linter` locks the layer *direction* (higher may import lower, never the reverse — including domain→adapters), and `scripts/check_core_purity.py` locks the *dependency set* (a static allowlist: only the standard library + `ghirbal` — the axis import-linter's name-blocklist purity contract misses, e.g. `import httpx`). Two honest limits: "stdlib" still spans the network/subprocess surface (`socket`, `urllib`, `subprocess`), so the no-network promise (INV-1) is a *separate* guard (the socket check in `tests/conftest.py`); and a static scan can't see `importlib.import_module`/`__import__`/`exec` imports (which read as a review red flag instead). Full details and the rest of the engineering rules live in [`../../CODING_STANDARDS.md`](../../CODING_STANDARDS.md).

## Alternatives considered
- **Layered MVC / a FastAPI-centric structure** — lets framework and vendor types leak into business logic, which rots an offline, swappable app. Rejected.
- **A plugin framework from day one** — premature; a static adapter registry is simpler and safer until a real external ecosystem exists.

## Consequences
- Model/parser/exporter backends are swappable via config, not code edits.
- The scoring core is pure → deterministic, unit-testable, and protected from a dead dependency (e.g., replacing PyMuPDF).
- Requires discipline: narrow ports, contract tests per port, no vendor imports in the core.
