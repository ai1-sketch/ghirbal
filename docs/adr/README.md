# Architecture Decision Records

Each ADR records **one** decision and its *why*. Accepted ADRs are **immutable** — to change a decision, add a new ADR that supersedes the old one (see [`../DOCUMENTATION_STANDARDS.md`](../DOCUMENTATION_STANDARDS.md) §4–5).

| # | Decision | Status |
|---|---|---|
| [0001](0001-local-offline-first.md) | Fully local & offline (data sovereignty) | Accepted |
| [0002](0002-local-web-app-single-device.md) | Local web app, single-device delivery | Accepted |
| [0003](0003-model-gemma-4-e2b.md) | Model: Gemma 4 E2B, local | Accepted |
| [0004](0004-evidence-first-scoring.md) | Evidence-first scoring; coverage % computed in code | Accepted |
| [0005](0005-no-embeddings-in-core.md) | No embeddings / RAG in the core | Accepted |
| [0006](0006-inputs-pdf-docx-vision-for-scanned.md) | Inputs: PDF/DOCX only; vision for scanned | Accepted |
| [0007](0007-license-agpl-open-source.md) | License: AGPL-3.0, free & open-source | Accepted |
| [0008](0008-tool-provider-decision-support.md) | Tool-provider philosophy; decision-support | Accepted |
| [0009](0009-name-identity-ghirbal.md) | Name & identity: Ghirbal | Accepted |
| [0010](0010-hexagonal-architecture.md) | Hexagonal (ports & adapters) architecture | Accepted |
| [0011](0011-design-for-evolution.md) | Design for evolution (open/closed) + extension axes | Accepted |
| [0012](0012-pdf-parser-pypdfium2.md) | PDF parsing via pypdfium2 | Superseded by [0026](0026-document-integrity-encoding-and-hidden-text.md) |
| [0013](0013-inference-backend-llamacpp.md) | Real inference backend: llama.cpp over loopback HTTP | Accepted |
| [0014](0014-scoring-prompt-and-gbnf-grammar.md) | Evidence-first scoring prompt + per-request GBNF grammar | Accepted |
| [0015](0015-rubric-assembly.md) | One rubric assembled from ≥1 sources (no "modes") | Accepted |
| [0016](0016-batch-flow-and-server-approval.md) | Batch flow: effort ∝ risk, server-side rubric approval | Accepted |
| [0017](0017-results-view.md) | Results view: 3 bands, on-demand evidence, client-side export | Accepted |
| [0018](0018-frontend-structure-contract-and-tests.md) | Front-end: ES-module structure + single-sourced Py↔JS contract + JS tests | Accepted |
| [0019](0019-binary-cv-upload.md) | Binary PDF/DOCX upload: base64 transport + hostile-parser hardening | Accepted |
| [0020](0020-logging.md) | Project-wide logging: stdlib, no port, PII-safe by construction | Accepted |
| [0021](0021-model-runtime.md) | Model runtime: Gemma 4 E2B on a supervised llama-server (CPU-first, auto-GPU) | Accepted |
| [0022](0022-let-the-model-think.md) | Let the model think: deliberation, three inputs, human-authored criteria | Accepted |
| [0023](0023-wrong-box-classifier-hardening.md) | Wrong-box classifiers: abstract markers + a strict tri-state parser | Accepted |
| [0024](0024-wizard-flow.md) | The screening wizard: one screen at a time, a pure reducer, honest origin | Accepted |
| [0025](0025-natural-language-injection-detection.md) | Natural-language prompt-injection detection: force review, never a silent fit | Accepted |
| [0026](0026-document-integrity-encoding-and-hidden-text.md) | Document integrity: the server decodes; text a human can't see is flagged | Accepted |
| [0027](0027-entailment-grounding-of-claims.md) | Ground a claim in its own evidence, with a model that takes no instructions | Accepted |
| [0028](0028-owner-session-seam.md) | Adapter-only owner/session storage seam | Accepted |
| [0029](0029-prompt-assets-code-coupled-no-port.md) | Prompt assets are code-coupled packaged constants — no prompt port | Accepted |
