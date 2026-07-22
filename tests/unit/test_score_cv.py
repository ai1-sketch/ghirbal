"""The scoring use-case end-to-end over the Fake backend (INV-3/4/5/8)."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.application.ports.inference import InferenceRequest, InferenceResult
from ghirbal.application.use_cases.score_cv import score_cv
from ghirbal.domain.cv import Block
from ghirbal.domain.errors import InvalidBlockIds, RubricNotApproved
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import BlockId, RequirementCategory, Verdict

_BLOCKS = (Block(BlockId("B1"), "Python for 6 years"), Block(BlockId("B2"), "Led a team"))


def _rubric(*, approved: bool = True) -> Rubric:
    return Rubric(
        requirements=(
            Requirement("r1", "5y python", RequirementCategory.MUST_HAVE),
            Requirement("r2", "leadership", RequirementCategory.NICE_TO_HAVE),
        ),
        version="v1",
        approved=approved,
    )


def _backend(payload: dict[str, Any]) -> FakeInferenceBackend:
    return FakeInferenceBackend(canned_text=json.dumps(payload))


class _CountingBackend(FakeInferenceBackend):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def infer(self, request: InferenceRequest) -> InferenceResult:
        self.calls += 1
        return super().infer(request)


class _ProvenanceBackend(FakeInferenceBackend):
    def infer(self, request: InferenceRequest) -> InferenceResult:
        return replace(
            super().infer(request),
            model_quantization="QAT-Q4-test",
            llama_cpp_build="b10015-test",
        )


def test_unapproved_rubric_refuses_to_score() -> None:
    with pytest.raises(RubricNotApproved):
        score_cv("cv1", _BLOCKS, _rubric(approved=False), FakeInferenceBackend())


@pytest.mark.parametrize(
    "blocks",
    [
        (Block(BlockId("B1"), "first"), Block(BlockId("B1"), "second")),
        (Block(BlockId(""), "unaddressable"),),
    ],
    ids=["duplicate", "empty"],
)
def test_invalid_block_ids_fail_closed_before_inference(blocks: tuple[Block, ...]) -> None:
    backend = _CountingBackend()
    with pytest.raises(InvalidBlockIds):
        score_cv("cv1", blocks, _rubric(), backend)
    assert backend.calls == 0  # no prompt pass saw ambiguous/unaddressable block ids (INV-3/4)


def test_repeated_block_id_is_deduped_in_evidence() -> None:
    # The grammar permits a repeated block id; the same quote must not render twice (core review).
    payload = {
        "requirements": [
            {"requirement_id": "r1", "verdict": "supported", "support_block_ids": ["B1", "B1"]}
        ]
    }
    card = score_cv("cv1", _BLOCKS, _rubric(), _backend(payload))
    r1 = next(s for s in card.scored if s.requirement_id == "r1")
    assert r1.evidence_block_ids == (BlockId("B1"),)
    assert r1.evidence_quotes == ("Python for 6 years",)


def test_duplicate_requirement_id_fails_closed_to_unassessable() -> None:
    # A tampered / non-grammar backend answering the SAME requirement twice is ambiguous — the
    # rubric domain rejects duplicate ids outright. It must fail closed to UNASSESSABLE -> review,
    # never a silently-kept arbitrary last verdict that could flip a review into a clean pass.
    payload = {
        "requirements": [
            {"requirement_id": "r1", "verdict": "unsupported", "support_block_ids": []},
            {"requirement_id": "r1", "verdict": "supported", "support_block_ids": ["B1"]},
        ]
    }
    card = score_cv("cv1", _BLOCKS, _rubric(), _backend(payload))
    r1 = next(s for s in card.scored if s.requirement_id == "r1")
    assert r1.verdict is Verdict.UNASSESSABLE  # dropped as ambiguous, not kept as "supported"
    assert card.needs_review is True  # an unassessable must-have -> review (INV-4)


def test_happy_path_full_coverage() -> None:
    backend = _backend(
        {
            "requirements": [
                {"requirement_id": "r1", "verdict": "supported", "support_block_ids": ["B1"]},
                {"requirement_id": "r2", "verdict": "supported", "support_block_ids": ["B2"]},
            ]
        }
    )
    card = score_cv("cv1", _BLOCKS, _rubric(), backend)
    assert card.coverage.percent == 100.0
    assert card.needs_review is False
    assert card.provenance.model_id == "fake"
    r1 = next(s for s in card.scored if s.requirement_id == "r1")
    assert r1.evidence_quotes == (
        "Python for 6 years",
    )  # the actual claim text, not the id (INV-3)


def test_scorecard_stamps_complete_provenance() -> None:
    payload = {
        "requirements": [
            {"requirement_id": "r1", "verdict": "supported", "support_block_ids": ["B1"]},
            {"requirement_id": "r2", "verdict": "supported", "support_block_ids": ["B2"]},
        ]
    }
    card = score_cv(
        "cv1",
        _BLOCKS,
        _rubric(),
        _ProvenanceBackend(canned_text=json.dumps(payload)),
        extractor="text/1",
        input_hash="f" * 64,
    )
    assert card.provenance.schema_version == "4"
    assert card.provenance.model_quantization == "QAT-Q4-test"
    assert card.provenance.llama_cpp_build == "b10015-test"
    assert card.provenance.extractor == "text/1"
    assert card.provenance.input_hash == "f" * 64


def test_positive_verdict_without_valid_anchor_is_downgraded() -> None:
    backend = _backend(
        {
            "requirements": [
                {"requirement_id": "r1", "verdict": "supported", "support_block_ids": ["B9"]},
                {"requirement_id": "r2", "verdict": "supported", "support_block_ids": ["B2"]},
            ]
        }
    )
    card = score_cv("cv1", _BLOCKS, _rubric(), backend)
    r1 = next(s for s in card.scored if s.requirement_id == "r1")
    assert r1.verdict is Verdict.UNASSESSABLE  # unanchored claim not trusted (INV-3)
    assert card.needs_review is True


def test_missing_requirement_is_unassessable() -> None:
    backend = _backend(
        {
            "requirements": [
                {"requirement_id": "r1", "verdict": "supported", "support_block_ids": ["B1"]}
            ]
        }
    )
    card = score_cv("cv1", _BLOCKS, _rubric(), backend)
    r2 = next(s for s in card.scored if s.requirement_id == "r2")
    assert r2.verdict is Verdict.UNASSESSABLE
    assert card.needs_review is True


def test_missing_must_have_flags_review_never_rejects() -> None:
    backend = _backend(
        {
            "requirements": [
                {"requirement_id": "r1", "verdict": "unsupported", "support_block_ids": []},
                {"requirement_id": "r2", "verdict": "supported", "support_block_ids": ["B2"]},
            ]
        }
    )
    card = score_cv("cv1", _BLOCKS, _rubric(), backend)
    assert card.coverage.must_have_gap is True
    assert card.needs_review is True


def test_malformed_model_output_fails_closed() -> None:
    card = score_cv("cv1", _BLOCKS, _rubric(), FakeInferenceBackend(canned_text="not json{{"))
    assert all(s.verdict is Verdict.UNASSESSABLE for s in card.scored)
    assert card.coverage.percent is None
    assert card.needs_review is True
