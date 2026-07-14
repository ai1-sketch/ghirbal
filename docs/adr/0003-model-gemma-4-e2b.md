# 0003 — Model: Gemma 4 E2B, local
- Status: Accepted
- Date: 2026-07-13

## Context
Local + offline on an ordinary CPU laptop (8–16GB) constrains us to a small quantized model, which must also be strong in Arabic and legally redistributable inside a free product.

## Decision
Default to **Gemma 4 E2B** (Apache 2.0, ~2.3B effective, native vision, 128K context) for the CPU tier, with **E4B** as an optional quality step-up. The founder empirically tested E2B and found its Arabic strong. A final **bake-off** (E2B/E4B vs Qwen3.5-4B vs Falcon-H1-Arabic) on real labelled Gulf CVs — at the exact ship quant — confirms the shipped model/quant before lock.

## Alternatives considered
- **Qwen3.5-4B** — strong Arabic, clean license; kept as the zero-risk bake-off alternative.
- **Larger models (26B MoE / server tier)** — better quality but need a GPU/server, which single-device (ADR-0002) rules out for the default.
- **Llama / Aya / Command-R** — licensing traps (Meta community terms, CC-BY-NC). Rejected for bundling.

## Consequences
- Redistribution is clean (Apache 2.0) — verify the exact GGUF's license before bundling.
- Vision capability lets scanned CVs be read without a separate OCR engine (ADR-0006).
- Quality ceiling of a ~2.3B model on CPU makes evidence-first design and fail-closed (ADR-0004) mandatory, not optional.
