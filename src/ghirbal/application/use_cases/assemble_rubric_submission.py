"""Use-case: decide what a /rubric submission MEANS, then assemble + store it (ADR-0022/0023).

The wrong-box gating ladder used to live inline in the HTTP endpoint (F041/F062/F080). It is
business POLICY, not transport: enforce the requirement budget, then decide whether the criteria
box actually holds a pasted DOCUMENT (a CV/JD) rather than a list — and if so assemble NOTHING —
otherwise author and store the rubric. Owning it here means a second inbound adapter can reuse the
exact decision and it is unit-testable without FastAPI (R-ARCH-6). The endpoint keeps only the
HTTP mapping of the TYPED outcome below.

The human authors every criterion (INV-8). This use-case never edits or blocks their text: the
document check is a WARNING that manufactures no garbage, and ``force_criteria`` is the human's
override for the rare misread so a real list is never permanently blocked.
"""

from __future__ import annotations

from dataclasses import dataclass

from ghirbal.application.ports.inference import InferenceBackend
from ghirbal.application.ports.rubric_store import RubricStore
from ghirbal.application.use_cases.classify_criteria import criteria_look_like_document
from ghirbal.application.use_cases.create_rubric import create_rubric
from ghirbal.application.use_cases.rubric_inputs import enforce_requirement_budget
from ghirbal.domain.rubric import Rubric


@dataclass(frozen=True)
class RubricSubmission:
    """The recruiter's raw inputs from the criteria form — the whole /rubric request, typed."""

    must_have_text: str
    nice_to_have_text: str = ""
    jd_context: str = ""
    suggested_must_have: str = ""
    suggested_nice_to_have: str = ""
    force_criteria: bool = False
    criteria_suggested: bool = False


@dataclass(frozen=True)
class DocumentDetected:
    """The model judged the criteria box to hold a whole document, not a list — nothing assembled.

    Symmetric with /suggest refusing a CV in the JD box (ADR-0022): the confirm screen shows the
    wrong-box warning and an override, so no garbage criteria are ever manufactured (INV-8).
    """


@dataclass(frozen=True)
class StoredRubric:
    """The criteria were assembled and durably stored — carries the STORE's truth (INV-4/8)."""

    rubric: Rubric


def assemble_rubric_submission(
    submission: RubricSubmission, store: RubricStore, backend: InferenceBackend
) -> DocumentDetected | StoredRubric:
    # Budget preflight FIRST, before the model runs (R-SEC-2): an over-limit list is rejected with
    # ResourceLimitExceeded and never reaches the wrong-box classifier.
    enforce_requirement_budget(submission.must_have_text, submission.nice_to_have_text)
    # Don't manufacture requirements from a pasted document (the ADR-0022 sin). The model decides by
    # TYPE, not length (a long criterion is legit; a newline-pasted document is all-short-lines).
    # Detect FIRST and, if it is a document, assemble and store NOTHING — return only the flag.
    # Skip the classify for our own unedited suggestion (criteria_suggested) — correct by
    # construction — or when the human overrode a warning (force_criteria). Otherwise classify.
    if (
        not submission.force_criteria
        and not submission.criteria_suggested
        and criteria_look_like_document(
            submission.must_have_text, submission.nice_to_have_text, backend
        )
    ):
        return DocumentDetected()
    rubric = create_rubric(
        submission.must_have_text,
        store,
        nice_to_have_text=submission.nice_to_have_text,
        jd_context=submission.jd_context,
        # Both suggestion boxes joined — provenance is matched against their union, so a line the
        # model drafted and the human kept verbatim is badged (ADR-0015).
        suggested_text=f"{submission.suggested_must_have}\n{submission.suggested_nice_to_have}",
    )
    return StoredRubric(rubric)
