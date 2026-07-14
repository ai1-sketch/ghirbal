"""The scorecard serde round-trips, and fails closed on a corrupt/tampered stored row (INV-3/9)."""

from __future__ import annotations

import pytest

from ghirbal.adapters.outbound.persistence.serde import scorecard_from_dict, scorecard_to_dict
from ghirbal.domain.errors import CorruptScorecard
from ghirbal.domain.scorecard import Provenance, Scorecard, ScoredRequirement
from ghirbal.domain.value_objects import BlockId, Coverage, Verdict


def _card(*, percent: float | None = 80.0) -> Scorecard:
    return Scorecard(
        cv_id="cv1",
        scored=(ScoredRequirement("r1", Verdict.SUPPORTED, (BlockId("B1"),), ("Python dev",)),),
        coverage=Coverage(percent=percent, assessed=1, unassessable=0, must_have_gap=False),
        provenance=Provenance("m", "0" * 64, "v1", "2", "1"),
        needs_review=False,
    )


def test_round_trip_preserves_every_field() -> None:
    card = _card()
    assert scorecard_from_dict(scorecard_to_dict(card)) == card
    assert scorecard_from_dict(scorecard_to_dict(_card(percent=None))).coverage.percent is None


def test_missing_evidence_key_fails_closed() -> None:
    data = scorecard_to_dict(_card())
    del data["scored"][0]["evidence_block_ids"]  # a tampered row loses its evidence
    with pytest.raises(CorruptScorecard):  # strict read -> fail closed, not silent empty evidence
        scorecard_from_dict(data)


def test_bool_percent_fails_closed() -> None:
    data = scorecard_to_dict(_card())
    data["coverage"]["percent"] = (
        True  # bool is an int subclass — must be rejected, not read as 1.0
    )
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(data)
