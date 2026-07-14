# 0005 — No embeddings / RAG in the core
- Status: Accepted
- Date: 2026-07-13

## Context
RAG/embeddings solve "the text is bigger than the context window" or "search fast across thousands of docs". Ghirbal's unit of work is one 5-page CV vs one JD (and comparison of ≤10 stored analyses) — neither problem applies.

## Decision
**No embeddings / no RAG in the core pipeline.** Each CV is read in full and evaluated against the explicit rubric; scoring is deterministic extraction + code, not semantic retrieval. Chunking a single CV would only hurt holistic judgment.

## Alternatives considered
- **Embed + retrieve relevant CV chunks** — unnecessary at 5-page granularity and harmful to whole-CV reasoning. Rejected.

## Consequences
- Simpler, faster, more auditable core; no vector store to manage.
- A vector index over *stored profiles* may be added **later, and only** for a "find similar candidates in the talent pool" search — never in the scoring path.
