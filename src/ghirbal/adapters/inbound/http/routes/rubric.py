"""The /rubric routes — assemble + suggest + approve (ADR-0016, KILL-1, R-ARCH-6).

Each handler validates input, invokes ONE use-case, and maps the result to HTTP — the wrong-box
gating POLICY now lives in ``assemble_rubric_submission`` (F041/F062/F080), so this endpoint only
maps its TYPED outcome. Inbound adapter: may import application + schemas, never bootstrap.
"""
# pyright: reportUnusedFunction=false
# ^ every route below is registered via a FastAPI decorator, which pyright's unused-function
#   check cannot see.

from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException

from ghirbal.adapters.inbound.http.routes.common import Deps
from ghirbal.adapters.inbound.http.schemas import (
    CreateRubricRequest,
    RubricOut,
    SuggestedCriteriaOut,
    SuggestRequirementsRequest,
    rubric_to_out,
)
from ghirbal.application.use_cases.assemble_rubric_submission import (
    DocumentDetected,
    RubricSubmission,
    assemble_rubric_submission,
)
from ghirbal.application.use_cases.suggest_requirements import suggest_requirements
from ghirbal.domain.errors import (
    CorruptRubric,
    GhirbalError,
    PersistenceError,
    ResourceLimitExceeded,
    RubricNotFound,
)

logger = logging.getLogger(__name__)


def _submission_out_or_http(submission: RubricSubmission, deps: Deps) -> RubricOut:
    # Invoke the wrong-box POLICY use-case and map its TYPED outcome to HTTP. A dropped durable
    # write is a server fault; typed input failures map to bounded client errors
    # (ResourceLimitExceeded->413, PersistenceError->500, GhirbalError->422).
    try:
        outcome = assemble_rubric_submission(submission, deps.rubric_store, deps.backend)
    except CorruptRubric as exc:
        # create_rubric reads the row back after the idempotent save; an unreadable stored rubric is
        # a server-side data fault (500), NOT a client 422 — the SAME mapping approve/analyze/batch
        # give CorruptRubric, so the status class can't drift between routes (F174).
        logger.error("event=corrupt_rubric exc_type=%s", "CorruptRubric")
        raise HTTPException(status_code=500, detail="stored rubric is unreadable") from exc
    except PersistenceError as exc:
        logger.error("event=rubric_persist_failed exc_type=%s", "PersistenceError")
        raise HTTPException(status_code=500, detail="could not store the rubric") from exc
    except ResourceLimitExceeded as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except GhirbalError as exc:
        raise HTTPException(status_code=422, detail=str(exc) or type(exc).__name__) from exc
    if isinstance(outcome, DocumentDetected):
        # The criteria box held a pasted document — assemble NOTHING, return only the flag.
        return RubricOut(
            version="", approved=False, requirements=[], criteria_look_like_document=True
        )
    return rubric_to_out(outcome.rubric)


def register_rubric_routes(api: FastAPI, deps: Deps) -> None:
    store = deps.rubric_store

    @api.post("/rubric")
    def create_rubric_route(body: CreateRubricRequest) -> RubricOut:
        submission = RubricSubmission(
            must_have_text=body.must_have_text,
            nice_to_have_text=body.nice_to_have_text,
            jd_context=body.jd_context,
            suggested_must_have=body.suggested_must_have,
            suggested_nice_to_have=body.suggested_nice_to_have,
            force_criteria=body.force_criteria,
            criteria_suggested=body.criteria_suggested,
        )
        return _submission_out_or_http(submission, deps)

    @api.post("/rubric/suggest")
    def suggest_route(body: SuggestRequirementsRequest) -> SuggestedCriteriaOut:
        # Drafts criteria FROM the JD to save typing; it stores nothing and creates no rubric — the
        # human edits the boxes and approves, so authorship (INV-8) stays with them. A model failure
        # returns empty boxes (fail-open is fine: nothing is scored, the human just types) rather
        # than a 500 that blocks the whole form.
        try:
            draft = suggest_requirements(body.jd_text, deps.backend)
        except GhirbalError:
            return SuggestedCriteriaOut(
                must_have_text="",
                nice_to_have_text="",
                truncated=True,
                not_a_job_description=False,
            )
        return SuggestedCriteriaOut(
            must_have_text=draft.must_have_text,
            nice_to_have_text=draft.nice_to_have_text,
            truncated=draft.truncated,
            not_a_job_description=draft.not_a_job_description,
        )

    @api.post("/rubric/{version}/approve")
    def approve_rubric_route(version: str) -> RubricOut:
        try:
            store.approve(version)  # the ONLY way approval is granted (INV-8)
            approved = store.get(version)
        except RubricNotFound as exc:
            raise HTTPException(status_code=404, detail="rubric not found") from exc
        except CorruptRubric as exc:
            logger.error(
                "event=corrupt_rubric rubric_version=%s exc_type=%s", version, "CorruptRubric"
            )
            raise HTTPException(status_code=500, detail="stored rubric is unreadable") from exc
        if approved is None:  # defensive: it existed a line ago
            raise HTTPException(status_code=404, detail="rubric not found")
        logger.info(
            "event=rubric_approved rubric_version=%s", version
        )  # the INV-8 human-audit line
        return rubric_to_out(approved)
