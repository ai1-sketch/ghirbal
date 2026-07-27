"""A scorecard records whether the grounding check RAN — the regime, never a guarantee (ADR-0027).

Without this, a scorecard from an install that never had the checker is byte-identical to one the
checker examined and passed: both `needs_review=false`. The rows outlive the config (SQLite is
append-only, and the packaged .exe is a real path to an unconfigured install), so "was this
grounded?" would be unanswerable for every stored row. Same shape as `model_trust`, same reason.

The naming carries a load: ACTIVE means claiming checks ran without an execution error, not that any
given claim was proven. A quantity-bearing requirement is deliberately declined as UNKNOWN, while a
checker fault stamps DEGRADED. Reading ACTIVE as "verified" would be the exact over-claim
`ProvenanceTrust` exists to prevent.
"""

from __future__ import annotations

import json

import pytest

from ghirbal.adapters.outbound.entailment.fake import FakeEntailmentChecker
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.persistence.serde import scorecard_from_dict, scorecard_to_dict
from ghirbal.application.ports.entailment import Entailment
from ghirbal.application.use_cases.score_cv import ParsedCv, score_cv
from ghirbal.bootstrap.settings import Settings
from ghirbal.domain.cv import Block
from ghirbal.domain.errors import CorruptScorecard
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import (
    BlockId,
    GroundingRegime,
    RequirementCategory,
    RequirementId,
    RubricVersion,
)

_RUBRIC = Rubric(
    (Requirement(RequirementId("r1"), "AWS certification", RequirementCategory.MUST_HAVE),),
    RubricVersion("v1"),
    approved=True,
)
_BLOCKS = (Block(BlockId("B1"), "AWS Certified Solutions Architect, 2022"),)
_CANNED = json.dumps(
    {
        "requirements": [
            {"requirement_id": "r1", "verdict": "supported", "support_block_ids": ["B1"]}
        ]
    }
)


def _score(entailment: FakeEntailmentChecker | None):
    return score_cv(
        ParsedCv("cv1", _BLOCKS),
        _RUBRIC,
        FakeInferenceBackend(canned_text=_CANNED),
        entailment=entailment,
    )


def test_no_checker_stamps_unavailable_not_silence() -> None:
    assert _score(None).provenance.grounding is GroundingRegime.UNAVAILABLE


def test_a_wired_checker_stamps_active() -> None:
    card = _score(FakeEntailmentChecker(Entailment.ENTAILED))
    assert card.provenance.grounding is GroundingRegime.ACTIVE


def test_the_two_regimes_are_distinguishable_even_when_both_pass() -> None:
    # THE point. Both agree, both needs_review=False, both 100% — and they must NOT be the same
    # record, because only one of them was actually checked.
    grounded = _score(FakeEntailmentChecker(Entailment.ENTAILED))
    ungrounded = _score(None)
    assert grounded.needs_review == ungrounded.needs_review is False
    assert grounded.coverage.percent == ungrounded.coverage.percent
    assert grounded.provenance != ungrounded.provenance  # the difference is recorded


def test_it_is_an_in_process_fact_env_cannot_forge() -> None:
    # `active` comes from the checker OBJECT's presence, never a config value — the same lesson
    # `verified` cost us: a settings-sourced flag would let env mint a proven-looking record.
    assert not hasattr(Settings(), "grounding")
    assert "grounding" not in Settings.model_fields


def test_serde_round_trips_the_regime() -> None:
    card = _score(FakeEntailmentChecker(Entailment.ENTAILED))
    assert (
        scorecard_from_dict(scorecard_to_dict(card)).provenance.grounding is GroundingRegime.ACTIVE
    )


def test_serde_round_trips_a_degraded_regime() -> None:
    card = _score(FakeEntailmentChecker(Entailment.ERROR))
    restored = scorecard_from_dict(scorecard_to_dict(card))
    assert card.needs_review is True
    assert restored.provenance.grounding is GroundingRegime.DEGRADED


def test_a_row_written_before_the_field_existed_reads_as_unavailable() -> None:
    # Truthful, not lossy: that install genuinely never ran the check.
    data = scorecard_to_dict(_score(FakeEntailmentChecker(Entailment.ENTAILED)))
    del data["provenance"]["grounding"]
    assert scorecard_from_dict(data).provenance.grounding is GroundingRegime.UNAVAILABLE


def test_a_forged_regime_fails_closed() -> None:
    data = scorecard_to_dict(_score(None))
    data["provenance"]["grounding"] = "definitely-checked-trust-me"
    # A tampered row cannot invent a regime: an unknown value is CorruptScorecard (serde's existing
    # contract, mirroring model_trust), never optimistically read as "active".
    with pytest.raises(CorruptScorecard, match="definitely-checked-trust-me"):
        scorecard_from_dict(data)
