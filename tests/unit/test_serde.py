"""The scorecard serde round-trips, and fails closed on a corrupt/tampered stored row (INV-3/9)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from ghirbal.adapters.outbound.persistence.serde import scorecard_from_dict, scorecard_to_dict
from ghirbal.domain.errors import CorruptScorecard
from ghirbal.domain.scorecard import Provenance, Scorecard, ScoredRequirement
from ghirbal.domain.value_objects import BlockId, Coverage, ProvenanceTrust, Verdict


def _card(*, percent: float | None = 80.0) -> Scorecard:
    return Scorecard(
        cv_id="cv1",
        scored=(ScoredRequirement("r1", Verdict.SUPPORTED, (BlockId("B1"),), ("Python dev",)),),
        coverage=Coverage(percent=percent, assessed=1, unassessable=0, must_have_gap=False),
        # VERIFIED (not the default) so the round-trip actually proves model_trust survives.
        provenance=Provenance(
            "m",
            "0" * 64,
            "v1",
            "2",
            "1",
            ProvenanceTrust.VERIFIED,
            model_quantization="QAT-Q4-test",
            llama_cpp_build="b10015-test",
            extractor="text/1",
            input_hash="f" * 64,
        ),
        # An unscored card (percent=None) MUST be review — the Scorecard invariant forbids a clean
        # pass over a coverage gap (INV-5), so this fixture cannot assert that illegal state.
        needs_review=percent is None,
    )


def test_round_trip_preserves_every_field() -> None:
    card = _card()
    restored = scorecard_from_dict(scorecard_to_dict(card))
    assert restored == card
    assert restored.provenance.model_quantization == "QAT-Q4-test"
    assert restored.provenance.llama_cpp_build == "b10015-test"
    assert restored.provenance.extractor == "text/1"
    assert restored.provenance.input_hash == "f" * 64
    assert scorecard_from_dict(scorecard_to_dict(_card(percent=None))).coverage.percent is None


def test_old_payload_without_new_provenance_fields_reads_without_data_loss() -> None:
    card = _card()
    data = scorecard_to_dict(card)
    data["provenance"]["schema_version"] = "3"
    for field in ("model_quantization", "llama_cpp_build", "extractor", "input_hash"):
        del data["provenance"][field]

    restored = scorecard_from_dict(data)
    expected_provenance = replace(
        card.provenance,
        schema_version="3",
        model_quantization="unknown",
        llama_cpp_build="unknown",
        extractor="unknown",
        input_hash="unknown",
    )
    assert restored == replace(card, provenance=expected_provenance)


def test_absent_model_trust_reads_as_unverified() -> None:
    # A row written before model_trust existed genuinely lacks it — the truthful, safe reading is
    # UNVERIFIED (we can't claim a hash was verified when the record never said so), not a crash.
    data = scorecard_to_dict(_card())
    del data["provenance"]["model_trust"]
    assert scorecard_from_dict(data).provenance.model_trust is ProvenanceTrust.UNVERIFIED


def test_forged_model_trust_fails_closed() -> None:
    # A tampered row can't invent a trust level: an unknown value is CorruptScorecard, not trusted.
    data = scorecard_to_dict(_card())
    data["provenance"]["model_trust"] = "super-verified"
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(data)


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


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("assessed", 1.9),
        ("assessed", "5"),
        ("assessed", True),
        ("unassessable", 1.9),
        ("unassessable", "5"),
        ("unassessable", False),
    ],
)
def test_coverage_counts_are_not_coerced(field: str, bad: object) -> None:
    data = scorecard_to_dict(_card())
    data["coverage"][field] = bad
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(data)


@pytest.mark.parametrize(
    ("section", "field", "bad"),
    [
        ("coverage", "must_have_gap", "false"),
        ("coverage", "must_have_gap", None),
        ("root", "needs_review", "false"),
        ("root", "needs_review", None),
    ],
)
def test_review_flags_are_not_coerced(section: str, field: str, bad: object) -> None:
    data = scorecard_to_dict(_card())
    target = data if section == "root" else data[section]
    target[field] = bad
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(data)


@pytest.mark.parametrize(
    "field",
    [
        "model_id",
        "model_sha256",
        "rubric_version",
        "prompt_version",
        "schema_version",
        "model_quantization",
        "llama_cpp_build",
        "extractor",
        "input_hash",
    ],
)
def test_provenance_strings_are_not_coerced(field: str) -> None:
    data = scorecard_to_dict(_card())
    data["provenance"][field] = None
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(data)


def test_a_non_citing_verdict_carrying_a_quote_fails_closed() -> None:
    # The exact fabricated-evidence tamper: flip the verdict to one that claims NOTHING while its
    # invented quote stays attached. "No evidence" + a quote is a contradiction, not a judgment —
    # the domain invariant rejects it at read time, never serves it as authoritative (INV-3/9).
    data = scorecard_to_dict(_card())
    data["scored"][0]["verdict"] = (
        "unsupported"  # keeps block ids + the quote from the SUPPORTED row
    )
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(data)


def test_a_citing_verdict_without_any_anchor_fails_closed() -> None:
    # A claim with nothing behind it is unrepresentable: strip the anchors but keep "supported".
    data = scorecard_to_dict(_card())
    data["scored"][0]["evidence_block_ids"] = []
    data["scored"][0]["evidence_quotes"] = []
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(data)


def test_mismatched_evidence_and_quote_counts_fail_closed() -> None:
    # Each anchor resolves to exactly one re-fetched quote (INV-3); a row where they diverge is
    # tampered — two ids but one quote can no longer say WHICH block the quote came from.
    data = scorecard_to_dict(_card())
    data["scored"][0]["evidence_block_ids"] = ["B1", "B2"]  # one quote, two ids
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(data)


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("requirement_id", 7),
        ("evidence_block_ids", [7]),
        ("evidence_quotes", [None]),
    ],
)
def test_scored_values_are_not_coerced(field: str, bad: object) -> None:
    data = scorecard_to_dict(_card())
    data["scored"][0][field] = bad
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(data)


def test_evidence_fields_must_be_lists_not_iterable_strings() -> None:
    data = scorecard_to_dict(_card())
    data["scored"][0]["evidence_block_ids"] = "B"
    data["scored"][0]["evidence_quotes"] = "Q"
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(data)


def test_negative_coverage_counts_fail_closed() -> None:
    data = scorecard_to_dict(_card())
    data["coverage"][
        "assessed"
    ] = -1  # an impossible count -> review, never a served number (INV-4)
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(data)


@pytest.mark.parametrize("percent", [150.0, -5.0])
def test_out_of_range_percent_fails_closed(percent: float) -> None:
    # A coverage % outside 0..100 is impossible in code; a stored one is tampered (INV-2/9).
    data = scorecard_to_dict(_card())
    data["coverage"]["percent"] = percent
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(data)


def test_coverage_counts_must_match_the_scored_requirements() -> None:
    data = scorecard_to_dict(_card())
    data["coverage"]["assessed"] = 2
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(data)


def test_unassessable_count_must_match_the_stored_verdicts() -> None:
    data = scorecard_to_dict(_card())
    data["scored"][0]["verdict"] = "unassessable"
    data["scored"][0]["evidence_block_ids"] = []
    data["scored"][0]["evidence_quotes"] = []
    data["needs_review"] = True
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(data)


def test_a_must_have_gap_marked_not_review_fails_closed() -> None:
    # The auto-pass tamper: a must-have gap (or any unassessable) with needs_review flipped to False
    # would serve a silent clean pass over an unmet mandatory requirement — the exact INV-5 failure.
    data = scorecard_to_dict(_card())
    data["coverage"]["must_have_gap"] = True
    data["needs_review"] = False
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(data)
