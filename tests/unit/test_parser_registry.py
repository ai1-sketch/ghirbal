"""The document-parser registry routes by extension and rejects unknowns (R-ARCH-5)."""

from __future__ import annotations

import pytest

from ghirbal.adapters.outbound.parsing.registry import RegistryDocumentParser
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.domain.errors import UnsupportedFormat


def test_routes_by_extension() -> None:
    registry = RegistryDocumentParser({".txt": TextDocumentParser(), ".md": TextDocumentParser()})
    blocks = registry.parse(b"first\n\nsecond", "cv.md").blocks
    assert len(blocks) == 2


def test_extension_match_is_case_insensitive() -> None:
    registry = RegistryDocumentParser({".txt": TextDocumentParser()})
    assert registry.parse(b"hello", "CV.TXT").blocks  # not empty


def test_unknown_extension_rejected() -> None:
    registry = RegistryDocumentParser({".txt": TextDocumentParser()})
    with pytest.raises(UnsupportedFormat):
        registry.parse(b"x", "cv.pdf")
