# 0006 — Inputs: PDF/DOCX only; vision for scanned
- Status: Accepted
- Date: 2026-07-13

## Context
Real CVs are messy (scanned, phone photos, two-column, RTL Arabic). Bad text extraction silently poisons scores — the biggest correctness risk. We must bound the input space.

## Decision
Accept **PDF and DOCX only** (no standalone image files). The app **auto-detects** image-only/scanned PDFs and reads them **directly with Gemma 4's native vision** — **no separate OCR engine** — flags them "scanned = lower accuracy", processes them in the **background queue** (vision on CPU is slow), and always surfaces them for review. A scanned CV is never silently ranked low.

## Alternatives considered
- **Bundle a traditional Arabic OCR engine (Tesseract/PaddleOCR):** larger bundle and another failure surface; Gemma 4 vision covers it. Rejected (may revisit if vision proves inadequate).
- **A static warning only (no detection):** reviewers noted a passive warning is insufficient when it changes rank; auto-detect + flag + review is required.

## Consequences
- Smaller, simpler stack (no separate OCR).
- Scanned CVs are slow and lower-confidence by design → background + review, never interactive.
- Vision output is still segmented into block IDs like any text (ADR-0004).
