"""Shared HTTP-route helpers: the injected ports bundle + the CV/rubric decoders (R-ARCH-6).

The pieces used by more than one route module live here so each route file holds only its own
concern. These are inbound-adapter helpers — they may import application + schemas, never bootstrap.
"""

from __future__ import annotations

import base64
import binascii
import threading
from dataclasses import dataclass, field

from ghirbal.adapters.inbound.http.schemas import (
    MAX_CONTENT_CHARS,
    MAX_CV_B64_CHARS,
    MAX_CV_BYTES,
    BatchCvIn,
)
from ghirbal.application.ports.document import DocumentParser
from ghirbal.application.ports.entailment import EntailmentChecker
from ghirbal.application.ports.inference import InferenceBackend
from ghirbal.application.ports.repository import ScorecardRepository
from ghirbal.application.ports.rubric_store import RubricStore
from ghirbal.application.use_cases.batch_runner import BatchJobRunner
from ghirbal.application.use_cases.batch_score import BatchCv
from ghirbal.domain.errors import ResourceLimitExceeded, RubricNotApproved, RubricNotFound
from ghirbal.domain.rubric import Rubric


@dataclass(frozen=True)
class Deps:
    parser: DocumentParser
    backend: InferenceBackend
    repo: ScorecardRepository
    rubric_store: RubricStore
    batch_runner: BatchJobRunner
    entailment: EntailmentChecker | None = None
    batch_decode_gate: threading.Lock = field(default_factory=threading.Lock)


def cv_bytes(content: str | None, content_b64: str | None) -> bytes:
    # Text -> UTF-8; binary -> a STRICT base64 decode (rejects non-alphabet bytes). The PER-CV size
    # budgets are enforced HERE, not as DTO field caps, so one oversize CV in a batch is a single
    # review row, not a 422 that drops the batch (INV-5, red-team D2); the aggregate body is bounded
    # by BodySizeLimitMiddleware. The "exactly one source" rule is checked here too — /analyze's DTO
    # already guarantees it, but a batch item does not (BatchCvIn is loose, red-team F6), so a
    # both/neither item becomes a review row instead of 422-ing the whole batch.
    # EVERY malformed input normalizes to binascii.Error so both callers route it identically —
    # /analyze -> 422, /batch -> a review row (INV-4/5). Two cases raise a plain ValueError that is
    # NOT a binascii.Error and would otherwise crash the whole request (red-team D1): a non-ASCII
    # content_b64, and text carrying a lone surrogate (e.g. JSON "\ud800") that UTF-8 can't encode.
    if (content is None) == (content_b64 is None):
        raise binascii.Error("exactly one of content / content_b64 is required")
    if content is not None:
        if len(content) > MAX_CONTENT_CHARS:
            raise ResourceLimitExceeded("CV text over the char budget")
        try:
            return content.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise binascii.Error("CV text is not valid UTF-8") from exc
    b64 = content_b64 or ""
    if len(b64) > MAX_CV_B64_CHARS:  # reject before the decode is allocated
        raise ResourceLimitExceeded("CV base64 over the char budget")
    try:
        raw = base64.b64decode(b64, validate=True)
    except ValueError as exc:  # binascii.Error (bad alphabet) OR non-ASCII str -> plain ValueError
        raise binascii.Error("CV base64 is invalid") from exc
    if len(raw) > MAX_CV_BYTES:
        raise ResourceLimitExceeded(f"decoded CV is {len(raw)} bytes, over the byte budget")
    return raw


def batch_cv(item: BatchCvIn) -> BatchCv:
    # In a batch, a malformed/oversize binary is a VISIBLE review row (b"" -> parser fails closed),
    # never a 422 that drops the whole batch — the other candidates still score (INV-4/5).
    try:
        data = cv_bytes(item.content, item.content_b64)
    except (binascii.Error, ResourceLimitExceeded):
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
