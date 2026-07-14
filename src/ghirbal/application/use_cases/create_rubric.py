"""Use-case: assemble a rubric from the user's inputs and store it PENDING (ADR-0015/0016).

Increment A wires typed must-haves only. JD extraction (Increment B) adds a second draft source
here — merged before assembly — without touching the store or the scorer.
"""

from __future__ import annotations

import logging

from ghirbal.application.ports.rubric_store import RubricStore
from ghirbal.application.use_cases.rubric_inputs import must_have_drafts
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.rubric_assembly import assemble_rubric

logger = logging.getLogger(__name__)


def create_rubric(must_have_text: str, store: RubricStore) -> Rubric:
    rubric = assemble_rubric(must_have_drafts(must_have_text))  # EmptyRubric if no requirements
    store.save(rubric)  # stored PENDING — only the human approves (INV-8)
    # Audit line: version + count only — the criteria prose (possibly PII) is never logged (R-PII-1)
    logger.info(
        "event=rubric_created rubric_version=%s requirement_count=%s",
        rubric.version,
        len(rubric.requirements),
    )
    return rubric
