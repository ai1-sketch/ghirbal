"""Map a Scorecard to/from its stored JSON shape (adapter-layer concern).

The stored payload is treated as untrusted at read time (INV-9): a malformed row
raises a typed ``CorruptScorecard`` rather than crashing the request.
"""

from __future__ import annotations

import json
import math
from typing import Any, cast

from ghirbal.domain.errors import CorruptScorecard
from ghirbal.domain.scorecard import Provenance, Scorecard, ScoredRequirement
from ghirbal.domain.value_objects import (
    BlockId,
    Coverage,
    GroundingRegime,
    ProvenanceTrust,
    Verdict,
)

# Version of THIS payload shape (distinct from the DB migration version).
SERDE_SCHEMA_VERSION = "1"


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
            "model_trust": card.provenance.model_trust.value,
            "grounding": card.provenance.grounding.value,
        },
        "scored": [
            {
                "requirement_id": s.requirement_id,
                "verdict": s.verdict.value,
                "evidence_block_ids": list(s.evidence_block_ids),
                "evidence_quotes": list(s.evidence_quotes),
            }
            for s in card.scored
        ],
    }


def scorecard_from_json(raw: str) -> Scorecard:
    """Decode a stored payload STRING into a Scorecard, inside the typed corruption boundary.

    ``json.loads`` must not run before this typed guard, or a non-JSON row raises a raw
    ``JSONDecodeError`` the repository's ``CorruptScorecard`` handler misses and the request 500s
    uncontrolled (R-CODE-3, INV-9). Owning the decode here keeps every malformed-payload path — bad
    JSON, wrong top-level type, bad shape — a single typed error.
    """
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError) as exc:
        raise CorruptScorecard("scorecard payload is not valid JSON") from exc
    if not isinstance(data, dict):
        raise CorruptScorecard("scorecard payload is not a JSON object")
    return scorecard_from_dict(cast(dict[str, Any], data))


def scorecard_from_dict(data: dict[str, Any]) -> Scorecard:
    try:
        return _parse(data)
    except (KeyError, ValueError, TypeError) as exc:
        raise CorruptScorecard(str(exc) or "malformed scorecard payload") from exc


def _parse(data: dict[str, Any]) -> Scorecard:
    cov = cast(dict[str, Any], data["coverage"])
    prov = cast(dict[str, Any], data["provenance"])
    scored = tuple(_parse_scored(cast(dict[str, Any], s)) for s in cast(list[Any], data["scored"]))
    coverage = Coverage(
        percent=_parse_percent(cov["percent"]),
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
        # A row written before model_trust existed genuinely lacks it — read it as UNVERIFIED (the
        # truthful, safe reading: we can't claim a hash was verified when the record never said so),
        # NOT CorruptScorecard. An invalid non-empty value still fails closed via the enum ctor.
        model_trust=ProvenanceTrust(str(prov.get("model_trust", ProvenanceTrust.UNVERIFIED.value))),
        # Same reading for grounding: a row written before the field existed genuinely never had
        # the check, so UNAVAILABLE is the truthful default, not a loss of information.
        grounding=GroundingRegime(str(prov.get("grounding", GroundingRegime.UNAVAILABLE.value))),
    )
    return Scorecard(str(data["cv_id"]), scored, coverage, provenance, bool(data["needs_review"]))


def _parse_scored(item: dict[str, Any]) -> ScoredRequirement:
    return ScoredRequirement(
        requirement_id=str(item["requirement_id"]),
        verdict=Verdict(str(item["verdict"])),
        # Strict indexing (not .get) — scorecard_to_dict ALWAYS writes both keys, so an absent one
        # means a corrupt/tampered row and must fail closed to CorruptScorecard, not silently drop
        # the evidence to empty (core review, INV-3/INV-9), matching requirement_id/verdict above.
        evidence_block_ids=tuple(
            BlockId(str(b)) for b in cast(list[Any], item["evidence_block_ids"])
        ),
        evidence_quotes=tuple(str(q) for q in cast(list[Any], item["evidence_quotes"])),
    )


def _parse_percent(raw: Any) -> float | None:
    if raw is None:
        return None
    # bool is an int subclass — a stored JSON `true` would otherwise slip through as 1.0 (review).
    if isinstance(raw, bool) or not isinstance(raw, int | float) or not math.isfinite(raw):
        raise TypeError(f"bad coverage.percent: {raw!r}")
    return float(raw)
