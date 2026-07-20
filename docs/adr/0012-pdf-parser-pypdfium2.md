# 0012 — PDF parsing via pypdfium2
- Status: **Superseded by [ADR-0026](0026-document-integrity-encoding-and-hidden-text.md)** — the
  code now uses **PyMuPDF**, chosen to detect human-invisible hidden text (a security need this ADR
  did not weigh). PyMuPDF is AGPL-3.0, which is compatible with Ghirbal's own AGPL-3.0 license, so
  the permissive-license rationale below no longer applies. Kept as the historical record.
- Date: 2026-07-14

## Context
The `DocumentParser` port needs a real PDF adapter (ADR-0006 accepts PDF/DOCX). ADR-0007 settled the *project* license as AGPL-3.0 and mentioned PyMuPDF; but the PDF library is an implementation choice we are free to make, and a permissive one keeps our options open and avoids forcing AGPL obligations via the parser.

## Decision
Use **pypdfium2** (Apache-2.0 / BSD-3, bindings to Google's PDFium) for PDF text extraction, behind a `PdfDocumentParser` adapter. A `RegistryDocumentParser` routes by file extension to the text or PDF parser (R-ARCH-5), wired in the composition root. A PDF with no text layer (a scan) fails closed with `ExtractionError` — vision-based reading of scans (ADR-0006) is deferred until the real model backend lands.

## Alternatives considered
- **PyMuPDF (fitz)** — capable, but AGPL/commercial-dual-licensed; pypdfium2 is permissive and lighter. Rejected for the parser.
- **pdfplumber / pypdf** — pure-Python, fine for simple PDFs but weaker on layout; pypdfium2's PDFium engine is more robust. Kept as fallbacks if needed.

## Consequences
- Adding PDF was a new adapter + one registry entry — **zero change to the domain or the core** (proves ADR-0011 / R-ARCH-12).
- Scanned PDFs are explicitly unsupported for now (fail closed, flagged) until vision is wired.
- pypdfium2 is an external, C-binding library; its calls are isolated in the adapter (R-ARCH-1) and treated as hostile input (INV-9).
