"""The document-parser port — the seam that makes input formats pluggable (R-ARCH-2/5).

A text parser today; PDF (pymupdf) and DOCX (python-docx) adapters slot in behind
this same port later, with no core change (ADR-0011).
"""

from __future__ import annotations

from typing import Protocol

from ghirbal.domain.cv import ParseResult


class DocumentParser(Protocol):
    def parse(self, data: bytes, filename: str) -> ParseResult: ...
