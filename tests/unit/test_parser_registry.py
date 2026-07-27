"""The document-parser registry routes by extension and rejects unknowns (R-ARCH-5).

Also the one place the two hidden-text adapters are compared to each other, since nothing else
imports both.
"""

from __future__ import annotations

import pytest

from ghirbal.adapters.outbound.parsing import docx_paint, pdf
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


def test_the_two_adapters_share_one_visibility_floor() -> None:
    # Both MEASURED security thresholds are defined twice (a PDF span and a DOCX run have nothing
    # in common to share an object through), bound only by a prose comment. Two copies of a number
    # ADR-0026 says must be RE-MEASURED before it changes is a silent one-format bypass waiting to
    # happen: lower one and the same white-on-white CV passes as a .docx and fails as a .pdf. No
    # abstraction (R-CODE-9) — just make the drift a red test instead of a quiet hole.
    assert pdf._MIN_CONTRAST == docx_paint._MIN_CONTRAST  # noqa: SLF001 — the point is the constant
    assert pdf._MIN_VISIBLE_PT == docx_paint._MIN_VISIBLE_PT  # noqa: SLF001
