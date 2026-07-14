"""Map a Scorecard to/from its stored JSON shape (adapter-layer concern).

Untrusted-at-read: the stored payload is parsed defensively at the boundary.
"""

from __future__ import annotations

from typing import Any

from ghirbal.domain.scorecard import Provenance, Scorecard, ScoredRequirement
from ghirbal.domain.value_objects import BlockId, Coverage, Verdict


def scorecard_to_dict(card: Scorecard) -> dict[str, Any]:
    return {
        "cv_id": card.cv_id,
        "needs_review": card.needs_review,
        "coverage": {
            "percent": card.coverage.percent,
            "assessed": card.coverage.assessed,
            "unassessable": card.coverage.unassessable,
            "must_have_gap": card.coverage.must_have_gap,
        },
        "provenance": {
            "model_id": card.provenance.model_id,
            "model_sha256": card.provenance.model_sha256,
            "rubric_version": card.provenance.rubric_version,
            "prompt_version": card.provenance.prompt_version,
            "schema_version": card.provenance.schema_version,
        },
        "scored": [
            {
                "requirement_id": s.requirement_id,
                "verdict": s.verdict.value,
                "evidence_block_ids": list(s.evidence_block_ids),
            }
            for s in card.scored
        ],
    }


def scorecard_from_dict(data: dict[str, Any]) -> Scorecard:
    cov: Any = data["coverage"]
    prov: Any = data["provenance"]
    scored = tuple(
        ScoredRequirement(
            requirement_id=str(item["requirement_id"]),
            verdict=Verdict(str(item["verdict"])),
            evidence_block_ids=tuple(BlockId(str(b)) for b in item["evidence_block_ids"]),
        )
        for item in data["scored"]
    )
    coverage = Coverage(
        percent=cov["percent"],
        assessed=int(cov["assessed"]),
        unassessable=int(cov["unassessable"]),
        must_have_gap=bool(cov["must_have_gap"]),
    )
    provenance = Provenance(
        model_id=str(prov["model_id"]),
        model_sha256=str(prov["model_sha256"]),
        rubric_version=str(prov["rubric_version"]),
        prompt_version=str(prov["prompt_version"]),
        schema_version=str(prov["schema_version"]),
    )
    return Scorecard(str(data["cv_id"]), scored, coverage, provenance, bool(data["needs_review"]))
