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
    CvId,
    GroundingRegime,
    ProvenanceTrust,
    RequirementId,
    ReviewReason,
    RubricVersion,
    Verdict,
)

# Version of THIS payload shape (distinct from the DB migration version). Additive fields do NOT
# bump it: old rows omit them and read as a safe default — the four provenance strings as unknown,
# and review_reasons (F053) as the empty set (R-DATA-2). A bump is only for a NON-additive change.
SERDE_SCHEMA_VERSION = 1  # the DB column is INTEGER; both consumers want an int (no cast)
_MAX_PERCENT = 100.0


def scorecard_to_dict(card: Scorecard) -> dict[str, Any]:
    return {
        "cv_id": card.cv_id,
        "needs_review": card.needs_review,
        # WHY the card needs review (F053), sorted for a byte-stable form — the cache key is exactly
        # the provenance (ADR-0022 §11), so serialization must be deterministic. Additive: an old
        # reader that never saw the key is unaffected; a new reader treats its absence as empty.
        "review_reasons": [r.value for r in sorted(card.review_reasons, key=lambda r: r.value)],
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
            "model_quantization": card.provenance.model_quantization,
            "llama_cpp_build": card.provenance.llama_cpp_build,
            "extractor": card.provenance.extractor,
            "input_hash": card.provenance.input_hash,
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
    cov = _req_object(data, "coverage")
    prov = _req_object(data, "provenance")
    scored = tuple(
        _parse_scored(_as_object(item, "scored item")) for item in _req_list(data, "scored")
    )
    coverage = _parse_coverage(cov, scored)
    provenance = Provenance(
        model_id=_req_str(prov, "model_id"),
        model_sha256=_req_str(prov, "model_sha256"),
        rubric_version=RubricVersion(_req_str(prov, "rubric_version")),
        prompt_version=_req_str(prov, "prompt_version"),
        schema_version=_req_str(prov, "schema_version"),
        # A row written before model_trust existed genuinely lacks it — read it as UNVERIFIED (the
        # truthful, safe reading: we can't claim a hash was verified when the record never said so),
        # NOT CorruptScorecard. An invalid non-empty value still fails closed via the enum ctor.
        model_trust=ProvenanceTrust(
            _optional_str(prov, "model_trust", ProvenanceTrust.UNVERIFIED.value)
        ),
        # Same reading for grounding: a row written before the field existed genuinely never had
        # the check, so UNAVAILABLE is the truthful default, not a loss of information.
        grounding=GroundingRegime(
            _optional_str(prov, "grounding", GroundingRegime.UNAVAILABLE.value)
        ),
        # Additive provenance fields keep payload-v1 rows readable (R-DATA-2). Missing means the
        # old row never recorded the fact; present-but-malformed still fails closed as corruption.
        model_quantization=_optional_str(prov, "model_quantization", "unknown"),
        llama_cpp_build=_optional_str(prov, "llama_cpp_build", "unknown"),
        extractor=_optional_str(prov, "extractor", "unknown"),
        input_hash=_optional_str(prov, "input_hash", "unknown"),
    )
    return Scorecard(
        CvId(_req_str(data, "cv_id")),  # stored row str -> the CV identity (INV-9 read boundary)
        scored,
        coverage,
        provenance,
        _req_bool(data, "needs_review"),
        _parse_review_reasons(data),
    )


def _parse_review_reasons(data: dict[str, Any]) -> frozenset[ReviewReason]:
    """Read the durable review causes additively (F053), the same pattern model_trust/grounding use.

    A row written before this field existed genuinely lacks it — read it as an EMPTY set (its causes
    are unknowable, but needs_review is untouched), NOT CorruptScorecard, so a real user's existing
    scorecards keep opening. A present-but-invalid value still fails closed via the enum ctor.
    """
    if "review_reasons" not in data:
        return frozenset()
    values = _req_list(data, "review_reasons")
    if any(not isinstance(value, str) for value in values):
        raise TypeError("every review_reasons item must be a string")
    return frozenset(ReviewReason(cast(str, value)) for value in values)


def _parse_scored(item: dict[str, Any]) -> ScoredRequirement:
    return ScoredRequirement(
        requirement_id=RequirementId(_req_str(item, "requirement_id")),
        verdict=Verdict(_req_str(item, "verdict")),
        # Strict indexing (not .get) — scorecard_to_dict ALWAYS writes both keys, so an absent one
        # means a corrupt/tampered row and must fail closed to CorruptScorecard, not silently drop
        # the evidence to empty (core review, INV-3/INV-9), matching requirement_id/verdict above.
        evidence_block_ids=tuple(
            BlockId(block_id) for block_id in _req_str_list(item, "evidence_block_ids")
        ),
        evidence_quotes=_req_str_list(item, "evidence_quotes"),
    )


def _parse_coverage(raw: dict[str, Any], scored: tuple[ScoredRequirement, ...]) -> Coverage:
    coverage = Coverage(
        percent=_parse_percent(raw["percent"]),
        assessed=_req_int(raw, "assessed"),
        unassessable=_req_int(raw, "unassessable"),
        must_have_gap=_req_bool(raw, "must_have_gap"),
    )
    if coverage.assessed + coverage.unassessable != len(scored):
        raise ValueError("coverage counts do not match the scored requirement count")
    actual_unassessable = sum(item.verdict is Verdict.UNASSESSABLE for item in scored)
    if coverage.unassessable != actual_unassessable:
        raise ValueError("coverage counts do not match the stored verdicts")
    if coverage.assessed == 0 and coverage.percent is not None:
        raise ValueError("coverage percent requires at least one assessed requirement")
    return coverage


def _parse_percent(raw: Any) -> float | None:
    if raw is None:
        return None
    # bool is an int subclass — a stored JSON `true` would otherwise slip through as 1.0 (review).
    if isinstance(raw, bool) or not isinstance(raw, int | float) or not math.isfinite(raw):
        raise TypeError("coverage.percent must be a finite number or null")
    if not 0.0 <= raw <= _MAX_PERCENT:
        raise ValueError("coverage.percent must be in 0..100")
    return float(raw)


def _req_int(data: dict[str, Any], key: str) -> int:
    raw = data[key]
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise TypeError(f"{key} must be an integer")
    return raw


def _req_bool(data: dict[str, Any], key: str) -> bool:
    raw = data[key]
    if not isinstance(raw, bool):
        raise TypeError(f"{key} must be a boolean")
    return raw


def _req_str(data: dict[str, Any], key: str) -> str:
    raw = data[key]
    if not isinstance(raw, str):
        raise TypeError(f"{key} must be a string")
    return raw


def _optional_str(data: dict[str, Any], key: str, default: str) -> str:
    if key not in data:
        return default
    return _req_str(data, key)


def _as_object(raw: Any, field: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise TypeError(f"{field} must be an object")
    return cast(dict[str, Any], raw)


def _req_object(data: dict[str, Any], key: str) -> dict[str, Any]:
    return _as_object(data[key], key)


def _req_list(data: dict[str, Any], key: str) -> list[Any]:
    raw = data[key]
    if not isinstance(raw, list):
        raise TypeError(f"{key} must be a list")
    return cast(list[Any], raw)


def _req_str_list(data: dict[str, Any], key: str) -> tuple[str, ...]:
    values = _req_list(data, key)
    if any(not isinstance(value, str) for value in values):
        raise TypeError(f"every {key} item must be a string")
    return tuple(cast(str, value) for value in values)
