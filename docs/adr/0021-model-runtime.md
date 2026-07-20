# 0021 — Model runtime: Gemma 4 E2B on a supervised llama-server (CPU-first, auto-GPU)

- Status: **Accepted** — shipped + proven end-to-end on 2026-07-15 (real judgments, CPU and GPU).
- Date: 2026-07-15

## Context
The whole product was built and validated against a `FakeInferenceBackend`; the last mile — a real
local model — was founder-blocked on the GGUF. The founder unblocked it ("رح تبدا رفع الموديل …
Gemma 4") and set the target hardware: **CPU by default, and automatically use a GPU when the user's
machine has one.** This ADR records the model, the runtime, and how the app owns it.

## Decision

1. **Model: Gemma 4 E2B, QAT‑Q4 (`unsloth/gemma-4-E2B-it-qat-GGUF`, file `…-UD-Q4_K_XL.gguf`, ~2.6 GB).**
   Released 2026-04, **Apache‑2.0 and ungated** — which *clears the licensing ship-gate* (no custom
   Gemma terms, no auth, compatible with the project's AGPL‑3.0) and lets the setup script fetch it
   without an account. QAT (quantization-aware training) gives the best quality at the smallest size
   — ideal for CPU. Multilingual (140+ langs, incl. Arabic) + 256K context.

2. **Runtime: llama.cpp `llama-server` over loopback (INV‑1).** The existing `LlamaCppBackend`
   (ADR‑0013) is the client; it POSTs the built prompt + **GBNF grammar** to the native `/completion`
   endpoint, so the grammar constraint (INV‑2/3/7) holds — the model still cannot emit a number.

3. **CPU‑first, auto‑GPU via Vulkan.** `bootstrap/model_server.py` probes `llama-server --list-devices`
   and picks the GPU with the most free VRAM that clears a budget (Vulkan build → covers NVIDIA / AMD
   / Intel), else the CPU build. `GHIRBAL_GPU_POLICY=auto|cpu|gpu` and `GHIRBAL_GPU_DEVICE=<name>` (e.g.
   "RTX") override — the escape hatch for a laptop that also has an integrated GPU.

4. **The app owns the model lifecycle (R‑RUN‑2).** With `GHIRBAL_MODEL_PATH` set, `python -m ghirbal`
   starts + health-checks + supervises `llama-server`, then the web app, and stops the model on
   shutdown — **one command**. On Windows the child is bound to a Job object with kill-on-close so it
   can never be orphaned. Empty `model_path` → the fake backend (dev/tests unchanged).

5. **Provenance + reproducibility.** The model SHA‑256 is stamped on every scorecard (INV‑6);
   `scripts/setup_model.py` fetches the model + both llama.cpp builds and **verifies the SHA** (a
   corrupt/tampered file fails loudly). The manifest (model id, source, SHA, license, pinned
   llama.cpp version) lives in that script.

## Proven (2026-07-15)
Real Gemma 4 judgments through the full pipeline: an Arabic requirement set against an English CV,
and a fully **Arabic (Gulf-style) CV** — correct verdicts, correct evidence blocks, code-computed
100 % coverage. The **safety-critical path holds**: for a requirement the CV never mentions (English
proficiency), the model did **not** fabricate evidence — it flagged the gap → `must_have_gap` →
human-review band (INV‑4/5). Both the CPU and the auto‑GPU (discrete RTX 4050) paths start, judge,
and stop cleanly via the supervisor.

## Consequences / accepted trade-offs
- **GPU is not always faster.** On a laptop, the first GPU inference was slower than CPU (cold VRAM
  load + Vulkan overhead). Hence CPU‑first is the default and `gpu_policy`/`gpu_device` override; on
  a warm server or a strong discrete GPU, offload wins.
- **Raw prompt, no Gemma chat template.** `/completion` passes the bilingual `judge.v1.txt` verbatim.
  It works (the grammar forces valid output), and wrapping it in Gemma's turn template is a *quality*
  lever to measure in the bake-off, not a correctness issue.
- **`unassessable` sometimes cites blocks** despite the prompt asking otherwise — harmless (the code
  treats it as a gap), a prompt/grammar refinement item.
- **Vision deferred.** Gemma 4 is multimodal; the `mmproj` projector (for scanned/image CVs) is
  available but not wired — text CVs only for now (a documented follow-up).
- **Context = 32768** by default (raised from 8192 and *measured* in [ADR-0022](0022-let-the-model-think.md) §9 to hold the JD + 84 CV blocks + the reasoning pass); tunable via `GHIRBAL_MODEL_CONTEXT_SIZE`.

## Residual — the next gate (needs the founder)
This ADR is the *runtime*. **Quality** (per-verdict accuracy, anchor precision, the Arabic bake-off,
the `unassessable`-rate ceiling, adversarial-injection stability) is measured by the golden-set eval
(`pytest -m golden`) — the harness is built, but the labeled **Gulf CVs** to run it on come from the
founder. Until then the runtime is proven; the judgment *quality* is not yet numerically validated.
