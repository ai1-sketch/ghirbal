# AI Architect — memory
_Updated: 2026-07-14_

## Mandate (1 line)
Own the hexagonal architecture, ports, and the evidence-first pipeline; keep the core pure and swappable.

## Decisions / patterns I've set
- Hexagonal layout is LIVE and mechanically enforced by `import-linter` (2 contracts KEPT): domain is pure (no fastapi/pydantic/adapters); layers = bootstrap > adapters > application > domain.
- **Reference SEAM pattern — follow it for every new port:** a narrow `Protocol` in `application/ports/`, a Fake adapter in `adapters/outbound/<cap>/`, and a shared contract-test in `tests/contract/`. First example lives: `InferenceBackend` + `FakeInferenceBackend` + `tests/contract/test_inference_backend.py`.
- Scoring is computed in code (`domain/value_objects.compute_coverage`) — fail-closed (`percent=None`), unassessable excluded, never model-emitted (INV-2/4).

## Open threads
- Scoring core (`application/use_cases/score_cv.py`) is built + green. Untrusted model JSON is parsed at the boundary with explicit `Any`+`cast` (keeps pyright strict clean; Any is fine in application, never domain). Ingestion (DocumentParser → Blocks) and persistence (ScorecardRepository → SQLite) not built yet — both follow the reference seam.

## Last context
Scaffold is green + red-teamed. Any new capability = a new port + fake + contract-test wired only in `bootstrap/composition.py`; never edit the core (R-ARCH-12, ADR-0010/0011). Rules: [[CODING_STANDARDS]] R-ARCH-*.
