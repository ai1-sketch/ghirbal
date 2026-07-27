# 0013 — Real inference backend: llama.cpp over loopback HTTP
- Status: Accepted
- Date: 2026-07-14

## Context
`FakeInferenceBackend` proved the pipeline; the product needs a real local model. The model runs best as a separate long-lived process (llama.cpp's `llama-server`) rather than loaded in-process on every request. The app must stay offline (INV-1) and deterministic (INV-6), and the model must never emit a score (INV-2).

## Decision
Add `LlamaCppBackend`, an **HTTP client** for a local `llama-server`, behind the existing `InferenceBackend` port:
- Talks to **loopback only** (`inference_url`, validated to a loopback host in settings) — nothing leaves the device (INV-1).
- Calls the native `/completion` endpoint with `temperature: 0.0` and a fixed `seed` (greedy, deterministic — INV-6), passing the caller's **GBNF grammar** to constrain output to valid ids + verdict enums (INV-7). Scoring stays in code (INV-2).
- Stamps every result with the configured `model_id` + `model_sha256` (provenance — INV-6).
- Maps every transport/protocol failure to a typed, fail-closed error — `BackendUnavailable` / `BackendTimeout` / `InvalidBackendResponse` (INV-4) — never a raw crash.
- The composition root selects `LlamaCppBackend` when `inference_url` is set, else the fake. **Default stays fake** until the founder supplies the GGUF + runs `llama-server`.

## Alternatives considered
- **llama-cpp-python (in-process)** — no sidecar, but heavy Windows build, reloads/holds the model in the web process, and couples the app's lifecycle to the model's. Rejected for the default; can be added as a second adapter later.
- **OpenAI-compatible `/v1/...` endpoint** — also offered by llama-server, but the native `/completion` has first-class GBNF grammar support, which we rely on. Kept as a fallback.

## Consequences
- Swapping in the real model is now **config, not code**: run `llama-server -m <gguf>` and set `GHIRBAL_INFERENCE_URL`.
- The adapter is fully unit-tested against a mocked HTTP transport (request shape, response parse, error mapping) — no network, no model needed in CI.
- **Founder-blocked for end-to-end:** real behaviour + the 3 validation gates (Arabic bake-off at ship quant, GGUF license, throughput) need the GGUF on real hardware.
- A process supervisor for `llama-server` (start/health/restart, R-RUN-2) is still to build; for now the operator runs it. *(Superseded on the runtime-ownership point by ADR-0021: `python -m ghirbal` now starts, health-checks, supervises, and stops `llama-server` itself.)*
