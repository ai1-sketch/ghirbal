"""Fail-closed events are visible with their exact fields (INV-4, ADR-0020)."""

from __future__ import annotations

import logging

import pytest

from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.application.use_cases.score_cv import score_cv
from ghirbal.domain.cv import Block
from ghirbal.domain.errors import RubricNotApproved
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import BlockId, RequirementCategory

_SCORE_LOGGER = "ghirbal.application.use_cases.score_cv"


def _rubric(*, approved: bool = True) -> Rubric:
    return Rubric(
        (Requirement("R1", "python", RequirementCategory.MUST_HAVE),), "vX", approved=approved
    )


def _blocks() -> tuple[Block, ...]:
    return (Block(BlockId("B1"), "Python developer"),)


def test_needs_review_and_unparseable_logged_with_fields(caplog: pytest.LogCaptureFixture) -> None:
    backend = FakeInferenceBackend(canned_text="{}")  # no verdicts -> unassessable -> needs_review
    with caplog.at_level(logging.WARNING, logger=_SCORE_LOGGER):
        score_cv("cv", _blocks(), _rubric(), backend)
    messages = [r.getMessage() for r in caplog.records]
    assert any(
        "event=needs_review" in m and "rubric_version=vX" in m and "must_have_gap=True" in m
        for m in messages
    )
    assert any("event=model_output_unparseable" in m and "raw_sha8=" in m for m in messages)


def test_rubric_not_approved_logged(caplog: pytest.LogCaptureFixture) -> None:
    with (
        caplog.at_level(logging.WARNING, logger=_SCORE_LOGGER),
        pytest.raises(RubricNotApproved),
    ):
        score_cv("cv", _blocks(), _rubric(approved=False), FakeInferenceBackend())
    assert any(
        "event=rubric_not_approved rubric_version=vX" in r.getMessage() for r in caplog.records
    )
