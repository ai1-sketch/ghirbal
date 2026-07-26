"""Every stored payload SHAPE this build promises to read, frozen as a literal (R-DATA-2, INV-9).

``SERDE_SCHEMA_VERSION`` cannot catch a build that TIGHTENS a read rule without bumping it, and one
already slipped through: ``evidence_quotes`` went from absent to strictly required while the version
stayed 1, so a row written by the earlier build now reads back as corrupt (red-team). A version
number is a label; these literals are the guard. They are FROZEN BYTES — never derived from the
current writer — so a non-additive change fails here instead of on a user's stored scorecard.

Adding an ADDITIVE field must leave every literal below passing (the reader defaults it). If one
starts failing, the change is not additive: keep the old shape readable, or bump
SERDE_SCHEMA_VERSION and dispatch the parser on it. Do NOT edit a literal to make a test pass.
"""

from __future__ import annotations

from typing import Any

import pytest

from ghirbal.adapters.outbound.persistence.serde import scorecard_from_dict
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
)

# ERA A — the oldest shape this build still reads: no model_trust, no grounding, none of the four
# added provenance strings, no review_reasons. Each absence has a DOCUMENTED safe default, asserted
# below one by one, so "old rows keep opening" is a test rather than a comment.
_ERA_A: dict[str, Any] = {
    "cv_id": "cv-era-a",
    "needs_review": False,
    "coverage": {"percent": 100.0, "assessed": 1, "unassessable": 0, "must_have_gap": False},
    "provenance": {
        "model_id": "gemma-3-4b",
        "model_sha256": "0" * 64,
        "rubric_version": "rv-1",
        "prompt_version": "p1",
        "schema_version": "s1",
    },
    "scored": [
        {
            "requirement_id": "r1",
            "verdict": "supported",
            "evidence_block_ids": ["B1"],
            "evidence_quotes": ["Python for 6 years"],
        }
    ],
}

# ERA B — the shape HEAD writes: every provenance field present, and the durable review causes.
_ERA_B: dict[str, Any] = {
    "cv_id": "cv-era-b",
    "needs_review": True,
    "review_reasons": ["injection_suspected"],
    "coverage": {"percent": 50.0, "assessed": 1, "unassessable": 0, "must_have_gap": False},
    "provenance": {
        "model_id": "gemma-3-4b",
        "model_sha256": "1" * 64,
        "rubric_version": "rv-2",
        "prompt_version": "p2",
        "schema_version": "s2",
        "model_trust": "verified",
        "grounding": "active",
        "model_quantization": "QAT-Q4_0",
        "llama_cpp_build": "b10015",
        "extractor": "text/1",
        "input_hash": "f" * 64,
    },
    "scored": [
        {
            "requirement_id": "r1",
            "verdict": "partial",
            "evidence_block_ids": ["B1"],
            "evidence_quotes": ["Some Python"],
        }
    ],
}


def test_era_a_reads_with_its_documented_defaults() -> None:
    # Not "it doesn't crash" — the exact card, so a default that silently CHANGES is caught too. An
    # unrecorded hash reads UNVERIFIED and an unrecorded check reads UNAVAILABLE: the truthful
    # readings, never a claim the row never made (INV-6). needs_review is untouched by any of it.
    assert scorecard_from_dict(_ERA_A) == Scorecard(
        cv_id=CvId("cv-era-a"),
        scored=(
            ScoredRequirement(
                RequirementId("r1"), Verdict.SUPPORTED, (BlockId("B1"),), ("Python for 6 years",)
            ),
        ),
        coverage=Coverage(percent=100.0, assessed=1, unassessable=0, must_have_gap=False),
        provenance=Provenance(
            model_id="gemma-3-4b",
            model_sha256="0" * 64,
            rubric_version=RubricVersion("rv-1"),
            prompt_version="p1",
            schema_version="s1",
            model_trust=ProvenanceTrust.UNVERIFIED,
            grounding=GroundingRegime.UNAVAILABLE,
            model_quantization="unknown",
            llama_cpp_build="unknown",
            extractor="unknown",
            input_hash="unknown",
        ),
        needs_review=False,
        review_reasons=frozenset(),
    )


def test_era_b_reads_every_recorded_field() -> None:
    card = scorecard_from_dict(_ERA_B)
    assert card.provenance.model_trust is ProvenanceTrust.VERIFIED
    assert card.provenance.grounding is GroundingRegime.ACTIVE
    assert card.provenance.model_quantization == "QAT-Q4_0"
    assert card.provenance.llama_cpp_build == "b10015"
    assert card.provenance.extractor == "text/1"
    assert card.provenance.input_hash == "f" * 64
    assert card.review_reasons == frozenset({ReviewReason.INJECTION_SUSPECTED})
    assert card.needs_review is True
    assert card.scored[0].evidence_quotes == ("Some Python",)


def test_the_pre_evidence_quotes_era_fails_closed_instead_of_reading_empty() -> None:
    # The history this file exists for, pinned as behaviour: the ORIGINAL payload carried no
    # evidence_quotes key at all. It is no longer readable, and SERDE_SCHEMA_VERSION was never
    # bumped when that changed — so the honest outcome for such a row is a typed refusal (the
    # operator keeps the older build, or restores), NEVER a card served with its evidence silently
    # emptied (INV-3/4/9). Recorded, not fixed: bumping now cannot retroactively re-label the row.
    stale = {**_ERA_A, "scored": [dict(_ERA_A["scored"][0])]}  # copied: _ERA_A stays frozen
    del stale["scored"][0]["evidence_quotes"]
    with pytest.raises(CorruptScorecard):
        scorecard_from_dict(stale)
