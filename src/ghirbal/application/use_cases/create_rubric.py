"""Use-case: assemble a rubric from the user's inputs and store it PENDING (ADR-0015/0016/0022).

The human authors every criterion (INV-8). Three inputs: the must-have box, the nice-to-have box,
and the job description carried as judging context (never a source of requirements — the model may
DRAFT criteria from it, but the human still writes/approves them, ADR-0022).
"""

from __future__ import annotations

import logging

from ghirbal.application.ports.rubric_store import RubricStore
from ghirbal.application.use_cases.rubric_inputs import (
    must_have_drafts,
    nice_to_have_drafts,
    suggested_lines,
)
from ghirbal.domain.errors import PersistenceError
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.rubric_assembly import assemble_rubric

logger = logging.getLogger(__name__)


def create_rubric(
    must_have_text: str,
    store: RubricStore,
    *,
    nice_to_have_text: str = "",
    jd_context: str = "",
    suggested_text: str = "",
) -> Rubric:
    # The three optional strings are keyword-only: they are same-typed and defaulted, so passing
    # them positionally let a nice_to_have/jd_context transposition typecheck and silently mis-score
    # (JD -> requirements, criteria -> context). Naming them at the call site removes that (F222).
    # Provenance baseline: the model's own JD draft (both boxes joined by the caller — provenance is
    # matched against their UNION), so a line kept verbatim is badged JD_EXTRACTED at the approval
    # gate (ADR-0015). Absent it, every line is TYPED — the pre-ADR-0015 behaviour, unchanged.
    suggested = suggested_lines(suggested_text)
    drafts = must_have_drafts(must_have_text, suggested) + nice_to_have_drafts(
        nice_to_have_text, suggested
    )
    rubric = assemble_rubric(drafts, jd_context)  # EmptyRubric if no requirements at all
    # Idempotent save: keeps an existing entry, which may ALREADY be approved (INV-8). Return the
    # STORE's truth, not our fresh (always-pending) object: re-submitting criteria that hash to an
    # approved version must report approved:true, not a stale false (Sonnet S1). The stored row is a
    # postcondition: returning the transient object after a dropped write would report false success
    # instead of failing closed (INV-4).
    store.save(rubric)
    stored = store.get(rubric.version)
    if stored is None:
        raise PersistenceError("rubric save completed without a durable row")
    # Audit line: version + counts + a bool — the criteria/JD prose (possibly PII) is never logged
    # (R-PII-1). injection_suspected on the JD is worth an operator seeing.
    logger.info(
        "event=rubric_created rubric_version=%s requirement_count=%s has_jd=%s injection=%s",
        stored.version,
        len(stored.requirements),
        bool(jd_context),
        stored.injection_suspected,
    )
    return stored
