"""Typed error categories for the domain and application layers — never swallowed (R-CODE-3)."""

from __future__ import annotations


class GhirbalError(Exception):
    """Base class for all Ghirbal domain/application errors."""


class ExtractionError(GhirbalError):
    """A document could not be read reliably — fail closed to review (INV-4)."""


class UnsupportedFormat(GhirbalError):
    """The input file type is not supported by this parser (INV-9)."""


class RubricNotApproved(GhirbalError):
    """Scoring was attempted against a rubric a human has not approved (INV-8)."""


class DuplicateRequirementIds(GhirbalError):
    """A rubric contains repeated requirement ids — the approved set is ambiguous (INV-8)."""


class InvalidBlockIds(GhirbalError):
    """Parsed CV block ids are blank or repeated — evidence anchors are ambiguous (INV-3/4)."""


class ResourceLimitExceeded(GhirbalError):
    """Input exceeded a published size/count budget (R-SEC-2)."""


class CorruptScorecard(GhirbalError):
    """A stored scorecard payload could not be read — fail closed, not a crash (INV-9)."""


class TooManyActiveJobs(GhirbalError):
    """Too many batch jobs are already running to accept another — shed load, don't grow unbounded
    (R-RUN-1, R-SEC-2). The caller should retry once one finishes."""


class BackendUnavailable(GhirbalError):
    """The local model server could not be reached (R-RUN-2)."""


class BackendTimeout(GhirbalError):
    """The local model server did not respond in time (R-RUN-2)."""


class InvalidBackendResponse(GhirbalError):
    """The local model server returned an unusable response (R-RUN-2)."""


class EmptyRubric(GhirbalError):
    """Rubric assembly had no requirements from any source — never score an empty rubric (INV-8)."""


class RubricNotFound(GhirbalError):
    """No stored rubric matches the requested version — cannot approve or score it (INV-8)."""


class CorruptRubric(GhirbalError):
    """A stored rubric payload could not be read — fail closed, not a crash (INV-9)."""


class PersistenceError(GhirbalError):
    """Durable state could not be written or verified — never report transient state (INV-4)."""
