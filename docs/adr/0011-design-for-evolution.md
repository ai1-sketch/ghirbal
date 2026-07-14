# 0011 — Design for evolution (open/closed) + extension axes
- Status: Accepted
- Date: 2026-07-13

## Context
A hard, standing requirement from the founder: Ghirbal must be extensible **at any moment**, at any stage. Concrete examples given (illustrative, not exhaustive): later run on **multiple devices at once**; add **GPU** execution; switch to a **different AI model**; and "many, many more". Today's choices (single-device, CPU, Gemma 4 E2B, PDF/DOCX) must be **deployment/configuration choices, never architectural assumptions** that block a future change.

## Decision
The whole codebase follows **open/closed**: *open to extension, closed to modification of the core*. Every capability that could plausibly change lives behind a **narrow port + a registry** (ADR-0010, R-ARCH-2/5), so a new one is **added**, never edited into the core. We do **not** pre-build the future (no speculative multi-user code), but the **seam exists from day one**. Each anticipated change axis and the seam that absorbs it:

| Change axis | Absorbed by (seam) | Effort when it happens |
|---|---|---|
| Run on GPU | `InferenceBackend` adapter + backend selection in config (CUDA>Vulkan>CPU) | config / adapter — no core change |
| Different model (Qwen, next GGUF) | `InferenceBackend` + model manifest; prompts/rubric are data | swap adapter/config + re-run golden set |
| **Multi-device / multi-user** | explicit actor/session seam kept from day one; storage carries an owner/session key; concurrency-safe DB + job runner; **add** an auth adapter + shared-store adapter later | add adapters — not a rewrite |
| New input format (RTF, image, …) | `DocumentParser` registry (keyed by MIME) | add adapter + register |
| New export format (JSON, XLSX, PDF) | `ReportExporter` registry | add adapter + register |
| New language | localization resources + rubric/gazetteer **data** | data, not code |
| Per-job-type rubric | versioned rubric packs (data assets, R-ARCH-11) | data, not code |
| Company shared server / Docker | packaging + the auth/shared-store adapters above | new deployment adapters |

To keep this real: **no single-"current-user" global state** (keep an explicit actor even with one user); storage schema is owner-keyed from the first migration; the job runner and DB access are concurrency-safe from the start.

## Alternatives considered
- **Build only for exactly today (single-device, CPU, one model) and refactor later** — "later" for an offline app means a rewrite; the seams cost almost nothing now and everything later. Rejected.
- **Build the extensions now (multi-user, GPU, plugin loader) speculatively** — violates YAGNI, adds surface and risk for features not yet needed. Rejected: build the *seam*, not the feature.

## Consequences
- Adding GPU, a new model, a new format/export/language becomes a config or adapter change, not a core edit.
- Single-device (ADR-0002) and CPU/E2B (ADR-0003) remain honest today while the door to multi-device/GPU/other-models stays open.
- Enforced by the same guards as ADR-0010 (`import-linter`, contract tests per port) plus the single-responsibility rules (R-CODE-5, banned god-modules): **one file/class/function = one job.**
