"""Map a Scorecard to/from its stored JSON shape (adapter-layer concern).

The stored payload is treated as untrusted at read time (INV-9): a malformed row
raises a typed ``CorruptScorecard`` rather than crashing the request.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Callable
from typing import Any, cast

from ghirbal.domain.errors import CorruptScorecard
from ghirbal.domain.scorecard import Provenance, Scorecard, ScoredRequirement
from ghirbal.domain.value_objects import (
    BlockId,
    Coverage,
    CvId,
    GroundingRegime,
    ProvenanceTrust,
    RequirementCategory,
    RequirementId,
    RequirementResult,
    ReviewReason,
    RubricVersion,
    Verdict,
    compute_coverage,
)

logger = logging.getLogger(__name__)

# Version of THIS payload shape (distinct from the DB migration version). Additive fields do NOT
# bump it: old rows omit them and read as a safe default — the four provenance strings as unknown,
# and review_reasons (F053) as the empty set (R-DATA-2). A bump is only for a NON-additive change.
# It stays 1 because no non-additive change has landed since: a bump whose "v2" parser is a copy of
# v1 would stamp rows with a version that identifies no distinct shape, destroying the one thing the
# number means. What a version gate cannot do anyway is catch a build that TIGHTENS a rule without
# bumping (evidence_quotes did exactly that) — so that guard is tests/unit/test_serde_eras.py, which
# freezes one payload literal per shape this build promises to read.
SERDE_SCHEMA_VERSION = 1  # the DB column is INTEGER; both consumers want an int (no cast)
_MAX_PERCENT = 100.0
# compute_coverage rounds to one decimal, so a legitimate percent can sit half a tenth outside the
# exact bound below. Float representation noise is ~1e-13, far under this.
_ROUNDING_SLACK = 0.05
_BOUND_PROBE = RequirementId("coverage-bound-probe")


def scorecard_to_dict(card: Scorecard) -> dict[str, Any]:
    return {
        "cv_id": card.cv_id,
        "needs_review": card.needs_review,
        # WHY the card needs review (F053), sorted so the stored bytes are a DETERMINISTIC function
        # of the card: a frozenset has no order, and an append-only record (R-DATA-2) whose bytes
        # change on re-serialization cannot be diffed or hashed. Additive: an old reader that never
        # saw the key is unaffected; a new reader treats its absence as empty.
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


class UnsupportedScorecardVersion(CorruptScorecard):
    """A stored row is from ANOTHER ERA — intact, but not readable by this build (R-DATA-2, INV-4).

    A SUBCLASS of CorruptScorecard on purpose: every existing handler keeps working (the row is
    still unservable, and fail-closed is still the outcome), while the two cases stop sharing one
    word. They are not the same event — damage means the operator's record is gone, an unsupported
    version means the record is fine and the BUILD is wrong — and the product told the operator the
    first thing when the second was true (audit C22).
    """


# Every payload era this build can read, keyed by the number the row declares. One entry today —
# the point is that a second one is an ADDITION here, next to the era it parses.
_PARSERS: dict[int, Callable[[str], Scorecard]] = {SERDE_SCHEMA_VERSION: scorecard_from_json}


def scorecard_reader(schema_version: object) -> Callable[[str], Scorecard]:
    """Pick the parser for a stored payload's DECLARED era — dispatch, not an equality gate.

    ``if schema_version != SERDE_SCHEMA_VERSION: raise`` reads a version and then refuses to use it
    for the one thing a version is for. Registering eras in ``_PARSERS`` means a future non-additive
    shape is ADDED (R-ARCH-5, open/closed) rather than edited in, and the honest outcome for a
    number this build does not know falls out of the lookup instead of being a second branch someone
    must remember to write (audit C22).
    """
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise CorruptScorecard(f"stored schema_version must be an integer, not {schema_version!r}")
    reader = _PARSERS.get(schema_version)
    if reader is None:
        raise UnsupportedScorecardVersion(
            f"this build reads scorecard payload version(s) {sorted(_PARSERS)}, and this row "
            f"declares {schema_version}; the record is intact — open it with the build that "
            "wrote it"
        )
    return reader


def scorecard_from_dict(data: dict[str, Any]) -> Scorecard:
    try:
        return _parse(data)
    except (KeyError, ValueError, TypeError) as exc:
        raise CorruptScorecard(str(exc) or "malformed scorecard payload") from exc


def _parse(data: dict[str, Any]) -> Scorecard:
    """Read a stored payload. RECORDED LIMIT: ``provenance.rubric_version`` is not RESOLVED here.

    It is the whole of INV-6 comparability — "these two candidates were judged against the same
    approved rubric" — and this boundary only proves it is a well-formed string. A card may
    therefore name a rubric that no longer exists (or never did), and be served without a word
    (audit C25). Resolving it means reading the rubrics table from the SCORECARD store, which is a
    cross-aggregate read this serde has no connection for and the port has no seam for; the honest
    move until that seam exists is to say so here rather than let the silence imply otherwise
    (INV-4). What IS re-derived on every read: the coverage percent's reachability from the stored
    verdicts, the counts, and the promoted columns (sqlite_repo._check_promoted_columns).
    """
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
    scorecards keep opening.

    A value this build does not KNOW is dropped rather than fatal, and the drop is reported. The
    asymmetry is deliberate and it is the safe direction: the enum is an openly growing list, so a
    newer build's reason arriving after a rollback used to make the ENTIRE card permanently
    unreadable (a 500) even though every verdict, quote and coverage number in it was intact
    (red-team). ``needs_review`` is stored independently and is untouched here, so the card still
    reaches the human — only the label is lost, and never silently (INV-4). Strictness stays where
    it defends something: an invented ``model_trust`` or ``grounding`` would let an unverifiable
    claim masquerade as proven; an invented review REASON can only ADD review, never remove one.

    What the drop is NOT is a defense against a local TAMPERER — and no unkeyed rule here could be.
    A stored row is text on the operator's own disk, so "no causes were recorded" and "the causes
    were deleted" are indistinguishable, and an edit that clears the causes AND ``needs_review`` AND
    the promoted column (sqlite_repo._check_promoted_columns) is served as a clean pass. Requiring
    the key, or making Scorecard's reasons->review implication an equality, would not close that —
    one edit satisfies both — while it WOULD break the rollback case above. Recorded, open: the
    closure is authenticating the row, not a fourth consistency rule (INV-5).
    """
    if "review_reasons" not in data:
        return frozenset()
    values = _req_list(data, "review_reasons")
    if any(not isinstance(value, str) for value in values):
        raise TypeError("every review_reasons item must be a string")
    known = {reason.value: reason for reason in ReviewReason}
    unknown = sum(1 for value in values if value not in known)
    if unknown:
        # The COUNT only — a value from a future build is untrusted text (R-PII-1, INV-9).
        logger.warning("event=unknown_review_reason count=%d", unknown)
    return frozenset(known[cast(str, value)] for value in values if value in known)


def _parse_scored(item: dict[str, Any]) -> ScoredRequirement:
    return ScoredRequirement(
        requirement_id=RequirementId(_req_str(item, "requirement_id")),
        verdict=Verdict(_req_str(item, "verdict")),
        # Strict indexing (not .get) — scorecard_to_dict ALWAYS writes both keys, so an absent one
        # means a corrupt/tampered row and must fail closed to CorruptScorecard, not silently drop
        # the evidence to empty (core review, INV-3/INV-9), matching requirement_id/verdict above.
        evidence_block_ids=_parse_block_ids(item),
        evidence_quotes=_req_str_list(item, "evidence_quotes"),
    )


def _parse_block_ids(item: dict[str, Any]) -> tuple[BlockId, ...]:
    """Anchors that can identify exactly ONE source block — the rule the scorer owns (INV-3, INV-9).

    ``score_cv._validate_block_ids`` rejects a blank anchor and ``_resolve`` dedups, so a blank,
    whitespace-only or repeated id is a shape no scoring run can emit. The read boundary accepted
    all three (red-team), i.e. it served scorecards no scorer could have produced — and a duplicated
    anchor carrying two DIFFERENT quotes showed the reviewer the same cited block saying two
    different things. Enforcing the scorer's own rule here costs nothing and keeps the two ends of
    the boundary from disagreeing about what an anchor is.

    What CANNOT be checked here: whether an anchor ever existed in the CV. Blocks are not persisted,
    so this is a WELL-FORMEDNESS check, not a resolution one — an id that never named a block is
    unreachable from the stored row alone.
    """
    raw = _req_str_list(item, "evidence_block_ids")
    if any(not block_id.strip() for block_id in raw):
        raise ValueError("evidence block ids must be non-empty")
    if len(set(raw)) != len(raw):
        raise ValueError("evidence block ids must be unique within a requirement")
    return tuple(BlockId(block_id) for block_id in raw)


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
    _check_percent_against_verdicts(coverage.percent, scored)
    return coverage


def _verdict_percent(verdict: Verdict) -> float:
    """What ONE assessed requirement carrying this verdict scores.

    Read from the domain's own computation rather than a second copy of the points table, so the
    guard below and ``compute_coverage`` can never disagree about the coverage policy (INV-2/6).
    """
    percent = compute_coverage(
        [RequirementResult(_BOUND_PROBE, RequirementCategory.NICE_TO_HAVE, verdict)]
    ).percent
    if percent is None:  # only UNASSESSABLE scores nothing, and the caller excludes it
        raise ValueError(f"verdict {verdict.value} has no point value")
    return percent


def _check_percent_against_verdicts(
    percent: float | None, scored: tuple[ScoredRequirement, ...]
) -> None:
    """The stored number must be REACHABLE from the stored verdicts (INV-2, INV-4, INV-5).

    ``percent``/100 is a weighted MEAN of the assessed verdicts' point values, and every weight is
    non-negative — so whatever the rubric's weights were (they are not persisted), the result cannot
    fall outside [min points, max points]. A row claiming 100% while every verdict is `unsupported`
    is therefore arithmetically impossible, and it was accepted and served as an authoritative clean
    pass with needs_review=false: the count cross-checks above reconcile the COUNTS with the
    verdicts, but nothing reconciled the one field the whole product exists to produce (red-team,
    four reproductions). This closes it weight-free, with no extra stored data.

    ``percent is None`` is legitimate (nothing assessable, or the assessable weights summed to zero)
    and carries no claim, so there is nothing to bound.
    """
    assessed = {item.verdict for item in scored if item.verdict is not Verdict.UNASSESSABLE}
    if percent is None or not assessed:
        return
    reachable = [_verdict_percent(verdict) for verdict in assessed]
    if not min(reachable) - _ROUNDING_SLACK <= percent <= max(reachable) + _ROUNDING_SLACK:
        raise ValueError("coverage percent is unreachable from the stored verdicts")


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
