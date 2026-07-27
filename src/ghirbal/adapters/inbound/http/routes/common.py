"""Shared HTTP-route helpers: the injected ports bundle + the CV/rubric decoders (R-ARCH-6).

The pieces used by more than one route module live here so each route file holds only its own
concern. These are inbound-adapter helpers — they may import application + schemas, never bootstrap.
"""

from __future__ import annotations

import base64
import threading
from dataclasses import dataclass, field

from fastapi import HTTPException

from ghirbal.adapters.inbound.http.schemas import (
    MAX_CONTENT_CHARS,
    MAX_CV_BYTES,
    BatchCvIn,
    b64_char_cap,
    has_exactly_one_source,
)
from ghirbal.application.ports.document import DocumentParser
from ghirbal.application.ports.entailment import EntailmentChecker
from ghirbal.application.ports.inference import InferenceBackend
from ghirbal.application.ports.repository import ScorecardRepository
from ghirbal.application.ports.rubric_store import RubricStore
from ghirbal.application.use_cases.batch_runner import BatchJobRunner
from ghirbal.application.use_cases.batch_score import BatchCv
from ghirbal.domain.errors import (
    BackendTimeout,
    BackendUnavailable,
    CorruptRubric,
    GhirbalError,
    InvalidBackendResponse,
    PersistenceError,
    ResourceLimitExceeded,
    RubricNotApproved,
    RubricNotFound,
    TooManyActiveJobs,
)
from ghirbal.domain.rubric import Rubric

# HTTP status semantics for infrastructure failures (503/500), whose 5xx/4xx boundary a specific-
# before-catch-all order pins (F010/F034/F021). A server-side timeout/backend-down/disk-full is NOT
# a client error: mapping it to 422 tells the browser "your request was invalid" when the request
# was fine and the server was not. 503 = "the model server is unavailable, retry"; 500 = a durable
# storage fault; 413 = the input was too big; the GhirbalError base stays the 422 catch-all.
_SERVICE_UNAVAILABLE = 503
_INTERNAL_ERROR = 500
_TOO_MANY = 429
_PAYLOAD_TOO_LARGE = 413
_UNPROCESSABLE = 422


@dataclass(frozen=True)
class Deps:
    parser: DocumentParser
    backend: InferenceBackend
    repo: ScorecardRepository
    rubric_store: RubricStore
    batch_runner: BatchJobRunner
    entailment: EntailmentChecker | None = None
    # The per-CV byte budget (GHIRBAL_MAX_CV_BYTES) create_app threads in, so admission (cv_bytes)
    # honours the SAME operator knob the parsers do — one authority (F033). Defaults to the domain
    # constant so a direct construction stays valid.
    max_cv_bytes: int = MAX_CV_BYTES
    batch_decode_gate: threading.Lock = field(default_factory=threading.Lock)


def ghirbal_http_error(exc: GhirbalError) -> HTTPException:
    """Map a domain error to its HTTP status — ONE authority shared by the single-CV and batch
    routes so the 5xx/4xx boundary can't drift between them (F010/F034/F021, R-ARCH-6).

    Ordered specific-first; the ``GhirbalError`` base is the 422 catch-all. A backend transport
    failure is the server's fault (503), a durable-storage fault is a 500, an over-budget input is a
    413, and too many live jobs is a 429 shed-load — none of these is a 422 client error. Details
    are fixed strings or the error's own PII-safe message; a CV never rides in an error body
    (R-PII-1).
    """
    if isinstance(exc, ResourceLimitExceeded):
        return HTTPException(status_code=_PAYLOAD_TOO_LARGE, detail=str(exc))
    if isinstance(exc, (BackendUnavailable, BackendTimeout, InvalidBackendResponse)):
        return HTTPException(status_code=_SERVICE_UNAVAILABLE, detail="model server unavailable")
    if isinstance(exc, TooManyActiveJobs):
        return HTTPException(status_code=_TOO_MANY, detail=str(exc))
    if isinstance(exc, CorruptRubric):
        return HTTPException(status_code=_INTERNAL_ERROR, detail="stored rubric is unreadable")
    if isinstance(exc, PersistenceError):
        return HTTPException(status_code=_INTERNAL_ERROR, detail="a storage error occurred")
    return HTTPException(status_code=_UNPROCESSABLE, detail=str(exc) or type(exc).__name__)


class InvalidCvContent(Exception):
    """A CV payload that cannot become bytes: neither/both source fields, non-UTF-8 text, or
    invalid base64. One HONEST adapter-local type (R-CODE-3) so both callers route malformed input
    identically — /analyze -> 422, /batch -> a review row — without smuggling the signal through a
    stdlib codec exception whose name would lie about two of the three raise sites."""


def cv_bytes(
    content: str | None, content_b64: str | None, max_cv_bytes: int = MAX_CV_BYTES
) -> bytes:
    # Text -> UTF-8; binary -> a STRICT base64 decode (rejects non-alphabet bytes). The PER-CV size
    # budgets are enforced HERE, not as DTO field caps, so one oversize CV in a batch is a single
    # review row, not a 422 that drops the batch (INV-5, red-team D2); the aggregate body is bounded
    # by BodySizeLimitMiddleware. `max_cv_bytes` is the operator knob (GHIRBAL_MAX_CV_BYTES)
    # threaded from create_app, so admission uses the SAME budget the parsers do (F033). The
    # "exactly one source" rule is checked here too — /analyze's DTO already guarantees it, but a
    # batch item does not (BatchCvIn is loose, red-team F6), so a both/neither item becomes a review
    # row instead of 422-ing the whole batch.
    # EVERY malformed input raises InvalidCvContent so both callers route it identically. The base64
    # decode and the UTF-8 encode raise raw stdlib codec errors (binascii.Error / a plain ValueError
    # for a non-ASCII content_b64; UnicodeEncodeError for a lone surrogate like JSON "\ud800"); each
    # is caught and re-raised as InvalidCvContent so no raw codec exception escapes to crash the
    # whole request (red-team D1).
    if not has_exactly_one_source(content, content_b64):
        raise InvalidCvContent("exactly one of content / content_b64 is required")
    if content is not None:
        if len(content) > MAX_CONTENT_CHARS:
            raise ResourceLimitExceeded("CV text over the char budget")
        try:
            return content.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise InvalidCvContent("CV text is not valid UTF-8") from exc
    b64 = content_b64 or ""
    if len(b64) > b64_char_cap(max_cv_bytes):  # reject before the decode is allocated
        raise ResourceLimitExceeded("CV base64 over the char budget")
    try:
        raw = base64.b64decode(b64, validate=True)
    except ValueError as exc:  # binascii.Error (bad alphabet) OR non-ASCII str -> plain ValueError
        raise InvalidCvContent("CV base64 is invalid") from exc
    if len(raw) > max_cv_bytes:
        raise ResourceLimitExceeded(f"decoded CV is {len(raw)} bytes, over the byte budget")
    return raw


def batch_cv(item: BatchCvIn, max_cv_bytes: int = MAX_CV_BYTES) -> BatchCv:
    # In a batch, a malformed/oversize binary is a VISIBLE review row (b"" -> parser fails closed),
    # never a 422 that drops the whole batch — the other candidates still score (INV-4/5).
    try:
        data = cv_bytes(item.content, item.content_b64, max_cv_bytes)
    except (InvalidCvContent, ResourceLimitExceeded):
        data = b""
    return BatchCv(item.cv_id, item.filename, data)


def approved_rubric(version: str, store: RubricStore) -> Rubric:
    # A CV is scored ONLY against a server-stored, HUMAN-APPROVED rubric (INV-8, KILL-1). Shared by
    # single-CV /analyze and the batch, so neither can score against a pending rubric.
    rubric = store.get(version)
    if rubric is None:
        raise RubricNotFound(version)
    if not rubric.approved:
        raise RubricNotApproved(version)
    return rubric
