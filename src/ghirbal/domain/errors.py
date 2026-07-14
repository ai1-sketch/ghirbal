"""Domain error types — typed, never swallowed (R-CODE-3)."""

from __future__ import annotations


class GhirbalError(Exception):
    """Base class for all Ghirbal domain/application errors."""


class ExtractionError(GhirbalError):
    """A document could not be read reliably — fail closed to review (INV-4)."""


class UnsupportedFormat(GhirbalError):
    """The input file type is not supported by this parser (INV-9)."""


class InvalidEvidenceAnchor(GhirbalError):
    """A verdict cited a block id that does not exist in the source (INV-3)."""


class RubricNotApproved(GhirbalError):
    """Scoring was attempted against a rubric a human has not approved (INV-8)."""
