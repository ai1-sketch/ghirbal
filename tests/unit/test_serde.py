"""The scorecard serde round-trips, and fails closed on a corrupt/tampered stored row (INV-3/9)."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ghirbal.adapters.outbound.persistence.serde import (
    scorecard_from_dict,
    scorecard_from_json,
    scorecard_to_dict,
)
from ghirbal.domain.errors import CorruptScorecard
from ghirbal.domain.scorecard import Provenance, Scorecard, ScoredRequirement
from ghirbal.domain.value_objects import (
    BlockId,
    Coverage,
    CvId,
    GroundingRegime,
    ProvenanceTrust,
    RequirementId,
    ReviewReason,
    RubricVersion,
    Verdict,
    requires_evidence,
)


def _card(*, percent: float | None = 80.0) -> Scorecard:
    return Scorecard(
        cv_id=CvId("cv1"),
        scored=(
            ScoredRequirement(
                RequirementId("r1"), Verdict.SUPPORTED, (BlockId("B1"),), ("Python dev",)
            ),
        ),
        coverage=Coverage(percent=percent, assessed=1, unassessable=0, must_have_gap=False),
        # VERIFIED (not the default) so the round-trip actually proves model_trust survives.
        provenance=Provenance(
            "m",
            "0" * 64,
            RubricVersion("v1"),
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


def test_review_reasons_survive_the_round_trip() -> None:
    # F053: the durable per-card causes must survive to disk and back, so the audit record can say
    # WHY a card was flagged — not just that it was.
    reasons = frozenset({ReviewReason.INJECTION_SUSPECTED, ReviewReason.UNGROUNDED_EVIDENCE})
    card = replace(_card(), needs_review=True, review_reasons=reasons)
    restored = scorecard_from_dict(scorecard_to_dict(card))
    assert restored.review_reasons == reasons
    assert restored == card


def test_old_payload_without_review_reasons_reads_as_empty_without_changing_review() -> None:
    # THE backward-compat gate (a real user has existing scorecards on disk): a row written before
    # review_reasons existed genuinely lacks the key. It MUST read as an EMPTY set — never
    # CorruptScorecard — and needs_review MUST be untouched, exactly the additive-read pattern
    # model_trust/grounding use, with no SERDE_SCHEMA_VERSION bump (F053).
    card = _card(percent=None)  # needs_review is True, but the old row recorded no causes
    data = scorecard_to_dict(card)
    del data["review_reasons"]  # hand-strip the key an old payload never wrote
    restored = scorecard_from_dict(data)
    assert restored.review_reasons == frozenset()
    assert restored.needs_review is True  # unchanged by the missing field


def test_review_reasons_present_but_not_review_fails_closed() -> None:
    # A tampered row carrying review CAUSES while claiming needs_review=False would hide a flagged
    # candidate as a clean pass. Here coverage does NOT force review (80%, no gap, all supported),
    # so only the reasons->review guard can catch it — the causes can't be silently disowned.
    card = replace(
        _card(), needs_review=True, review_reasons=frozenset({ReviewReason.INJECTION_SUSPECTED})
    )
    data = scorecard_to_dict(card)
    data["needs_review"] = False
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(data)


def test_a_forged_review_reason_fails_closed() -> None:
    # A row cannot invent a cause: an unknown value is CorruptScorecard, mirroring model_trust.
    card = replace(
        _card(), needs_review=True, review_reasons=frozenset({ReviewReason.MUST_HAVE_GAP})
    )
    data = scorecard_to_dict(card)
    data["review_reasons"] = ["definitely-a-real-reason"]
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(data)


@st.composite
def _scorecards(draw: st.DrawFn) -> Scorecard:
    # Full Unicode minus surrogates (codec="utf-8" keeps Arabic, bidi controls, zero-width — the
    # inputs a hand-written fixture never enumerates, R-TEST-3), on the text this product sees.
    chars = st.characters(codec="utf-8")
    text = st.text(chars, max_size=6)
    ids = st.text(chars, min_size=1, max_size=6)
    scored: list[ScoredRequirement] = []
    for _ in range(draw(st.integers(min_value=1, max_value=4))):
        verdict = draw(st.sampled_from(list(Verdict)))
        if requires_evidence(verdict):
            count = draw(st.integers(min_value=1, max_value=3))
            block_ids = tuple(BlockId(draw(ids)) for _ in range(count))
            quotes = tuple(draw(text) for _ in range(count))
        else:
            block_ids, quotes = (), ()
        scored.append(ScoredRequirement(RequirementId(draw(ids)), verdict, block_ids, quotes))
    scored_t = tuple(scored)
    assessed = sum(1 for s in scored_t if s.verdict is not Verdict.UNASSESSABLE)
    any_unassessable = assessed != len(scored_t)
    if assessed == 0:
        percent: float | None = None  # serde forbids a percent with nothing assessed
    else:
        percent = draw(st.one_of(st.none(), st.floats(min_value=0, max_value=100, allow_nan=False)))
    must_have_gap = draw(st.booleans())
    coverage = Coverage(percent, assessed, len(scored_t) - assessed, must_have_gap)
    reasons = draw(st.frozensets(st.sampled_from(list(ReviewReason))))
    # Both Scorecard invariants must hold, or the card is unbuildable: reasons OR coverage force it.
    needs_review = bool(reasons) or must_have_gap or percent is None or any_unassessable
    provenance = Provenance(
        model_id=draw(text),
        model_sha256=draw(text),
        rubric_version=RubricVersion(draw(text)),
        prompt_version=draw(text),
        schema_version=draw(text),
        model_trust=draw(st.sampled_from(list(ProvenanceTrust))),
        grounding=draw(st.sampled_from(list(GroundingRegime))),
        model_quantization=draw(text),
        llama_cpp_build=draw(text),
        extractor=draw(text),
        input_hash=draw(text),
    )
    return Scorecard(CvId(draw(text)), scored_t, coverage, provenance, needs_review, reasons)


@settings(max_examples=50, derandomize=True, deadline=None)
@given(card=_scorecards())
def test_any_valid_scorecard_survives_to_dict_from_json(card: Scorecard) -> None:
    # F035: the serde round-trip is a pure function with a crisp invariant — a property, not three
    # hand-picked fixtures. Every generated card (its review reasons AND hostile Unicode ids/quotes)
    # must survive to_dict -> JSON -> from_json unchanged (R-TEST-3, INV-9). Deterministic + fast.
    assert scorecard_from_json(json.dumps(scorecard_to_dict(card))) == card
