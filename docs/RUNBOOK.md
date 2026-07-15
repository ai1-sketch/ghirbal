# Runbook — running Ghirbal with the real model

Ghirbal runs fully local + offline. Without a model it uses a fail-closed fake backend (every CV
lands in review); with a model configured it starts and supervises a local `llama-server` itself
(ADR‑0021). All traffic is loopback (INV‑1).

## One-time setup (fetches ~2.6 GB, once)
```
uv run python scripts/setup_model.py
```
This downloads the Gemma 4 E2B QAT‑Q4 GGUF (Apache‑2.0, verified by SHA‑256) and the CPU + Vulkan
llama.cpp builds into the OS app-data dir, then prints the exact environment to run with.

## Run (one command)
Set the three variables the setup script printed, then:
```
uv run python -m ghirbal
```
`python -m ghirbal` starts `llama-server` (CPU‑first, auto‑GPU if a capable one is present), waits
for it to be healthy, starts the web app, and stops the model on exit. Open `http://127.0.0.1:8756`.

## Configuration (all `GHIRBAL_*` env vars)
| Variable | Default | Meaning |
|---|---|---|
| `GHIRBAL_MODEL_PATH` | *(empty)* | path to the GGUF. Empty → the fake backend (no model). |
| `GHIRBAL_LLAMA_DIR` | *(empty)* | dir holding the `cpu/` and `vulkan/` llama.cpp builds. |
| `GHIRBAL_GPU_POLICY` | `auto` | `auto` (CPU-first, offload to a capable GPU) · `cpu` · `gpu`. |
| `GHIRBAL_GPU_DEVICE` | *(empty)* | force a device by name substring, e.g. `RTX`, when `auto` mispicks. |
| `GHIRBAL_MODEL_PORT` | `18080` | loopback port for the managed llama-server. |
| `GHIRBAL_MODEL_CONTEXT_SIZE` | `8192` | context window; raise for very long CVs. |
| `GHIRBAL_INFERENCE_MODEL_SHA256` | *(zeros)* | expected model SHA. **Supervisor path:** the app hashes the served GGUF itself and hard-stops on a mismatch — the scorecard SHA is the real served bytes (`provenance.model_trust = verified`). **Manual path:** operator-asserted, and the scorecard says so structurally (`model_trust = asserted`, or `unverified` if unset). Accepts upper/lower case. |

## Troubleshooting
- **GPU slower than CPU?** On modest/laptop GPUs the first inference can be slower (cold VRAM +
  Vulkan overhead). Set `GHIRBAL_GPU_POLICY=cpu`, or `GHIRBAL_GPU_DEVICE=<discrete-gpu-name>`.
- **Port already in use.** Change `GHIRBAL_MODEL_PORT` (the app port is `GHIRBAL_PORT`, default 8756).
- **See which device it chose.** The startup log line `event=model_server_start backend=… main_gpu=…`
  reports CPU vs Vulkan and the device. `llama-server --list-devices` (in the Vulkan build) lists GPUs.
- **Advanced / already running a server.** Skip the supervisor by leaving `GHIRBAL_MODEL_PATH` empty
  and setting `GHIRBAL_INFERENCE_URL=http://127.0.0.1:<port>` to point at your own llama-server. On
  this path Ghirbal never sees the model file, so the scorecard's provenance SHA is only what you put
  in `GHIRBAL_INFERENCE_MODEL_SHA256` — zeros if you leave it unset. This isn't merely a doc caveat:
  every scorecard carries `provenance.model_trust`, stamped `asserted` (or `unverified`) on this path
  and only `verified` on the supervisor path, so the two can never be confused in the data (INV-6).
