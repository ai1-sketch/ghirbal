"""What a stored payload PROMISES, pinned mechanically to its declared version (audit C22).

Two stored shapes carry the product's durable state: the scorecard payload (versioned by a column)
and the rubric payload (which carried no version at all — so a non-additive requirement-shape change
would have un-opened every stored rubric at once, destroying the ``approved`` flag INV-8 refuses to
score without). Both now declare a version, and both are held to it here by the same gate.

The gate is the REQUIRED-KEY SET, and it is DERIVED, never declared: every key in a freshly written
payload is deleted in turn and the reader is asked whether it still opens. A key the reader refuses
to do without is required; the set is hashed and frozen per version below. Tightening a rule (the
change a version number cannot catch, and the one that already slipped through once with
``evidence_quotes``) therefore fails in CI as a digest mismatch, instead of failing later on a real
user's disk. Adding a genuinely ADDITIVE field leaves the digest untouched, which is the point.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

import pytest

from ghirbal.adapters.outbound.persistence import rubric_serde
from ghirbal.adapters.outbound.persistence.rubric_serde import (
    RUBRIC_PAYLOAD_VERSION,
    requirements_to_dict,
    rubric_from_stored,
)
from ghirbal.adapters.outbound.persistence.serde import (
    _PARSERS,
    SERDE_SCHEMA_VERSION,
    UnsupportedScorecardVersion,
    scorecard_from_dict,
    scorecard_reader,
    scorecard_to_dict,
)
from ghirbal.application.use_cases.rubric_inputs import must_have_drafts
from ghirbal.domain.errors import CorruptRubric, CorruptScorecard
from ghirbal.domain.rubric_assembly import assemble_rubric
from ghirbal.domain.scorecard import Provenance, Scorecard, ScoredRequirement
from ghirbal.domain.value_objects import (
    BlockId,
    Coverage,
    CvId,
    RequirementId,
    RubricVersion,
    Verdict,
)


def _card() -> Scorecard:
    return Scorecard(
        cv_id=CvId("cv1"),
        scored=(
            ScoredRequirement(RequirementId("r1"), Verdict.SUPPORTED, (BlockId("B1"),), ("quote",)),
        ),
        coverage=Coverage(percent=100.0, assessed=1, unassessable=0, must_have_gap=False),
        provenance=Provenance("fake", "0" * 64, RubricVersion("v1"), "1", "1"),
        needs_review=True,
    )


def _key_paths(node: dict[str, Any], prefix: str = "") -> list[str]:
    """Every key in a payload, nested objects and list-of-object elements included."""
    paths: list[str] = []
    for key, value in node.items():
        path = f"{prefix}{key}"
        paths.append(path)
        if isinstance(value, dict):
            paths.extend(_key_paths(value, f"{path}."))  # type: ignore[arg-type]
        elif isinstance(value, list) and value and isinstance(value[0], dict):
            paths.extend(_key_paths(value[0], f"{path}[]."))  # type: ignore[arg-type]
    return paths


def _without(payload: dict[str, Any], path: str) -> dict[str, Any]:
    probe = copy.deepcopy(payload)
    node: Any = probe
    parts = path.split(".")
    for part in parts[:-1]:
        node = node[part[:-2]][0] if part.endswith("[]") else node[part]
    last = parts[-1]
    del (node[last[:-2]][0] if last.endswith("[]") else node)[last.removesuffix("[]")]
    return probe


def _required_keys(payload: dict[str, Any], read: Any) -> frozenset[str]:
    """The keys the reader REFUSES to do without — established by deletion, not by declaration."""
    required: set[str] = set()
    for path in _key_paths(payload):
        try:
            read(_without(payload, path))
        except Exception:  # noqa: BLE001 — any refusal at all means the key is load-bearing
            required.add(path)
    return frozenset(required)


def _digest(keys: frozenset[str]) -> str:
    return hashlib.sha256("\n".join(sorted(keys)).encode("utf-8")).hexdigest()[:16]


def _read_rubric_payload(payload: dict[str, Any]) -> tuple[object, ...]:
    items = rubric_serde._requirement_items(payload)
    return tuple(rubric_serde._parse_req(item) for item in items)


# FROZEN. A digest that changes means the set of keys this build refuses to open without has
# changed — a NON-additive change — so the declared version must move with it. Do not edit a digest
# to make the test pass; that is the whole failure mode this gate exists to make impossible.
_REQUIRED_KEY_DIGESTS = {
    # cv_id, needs_review, the four coverage fields, the five original provenance strings, and the
    # four scored-item fields. The additive ones (model_trust, grounding, the four later provenance
    # strings, review_reasons) are deliberately absent — that is what "additive" means here.
    ("scorecard payload", SERDE_SCHEMA_VERSION): "e769a33c4a763a23",
    # schema_version, requirements, and the five requirement fields.
    ("rubric payload", RUBRIC_PAYLOAD_VERSION): "04e84541e0e2cf77",
}
_SHAPES = {
    "scorecard payload": (lambda: scorecard_to_dict(_card()), scorecard_from_dict),
    "rubric payload": (
        lambda: requirements_to_dict(assemble_rubric(must_have_drafts("python"))),
        _read_rubric_payload,
    ),
}


@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_the_required_key_set_of_every_stored_shape_matches_its_declared_version(
    shape: str,
) -> None:
    build, read = _SHAPES[shape]
    required = _required_keys(build(), read)
    version = SERDE_SCHEMA_VERSION if shape == "scorecard payload" else RUBRIC_PAYLOAD_VERSION
    assert _digest(required) == _REQUIRED_KEY_DIGESTS[(shape, version)], (
        f"{shape} v{version} now requires {sorted(required)} — if that is a deliberate "
        "non-additive change, bump the version and register a parser for the old era"
    )


@pytest.mark.parametrize("declared", [-1, 0, 2, 7, 999])
def test_a_payload_version_this_build_cannot_read_is_reported_as_another_era_not_as_damage(
    declared: int,
) -> None:
    # "unsupported version" and "corrupt" are not the same event: damage means the operator's record
    # is gone, an unsupported version means the record is fine and the BUILD is wrong. The equality
    # gate reported both as CorruptScorecard and the HTTP layer rendered it "stored scorecard is
    # unreadable" — a 500 about an intact row (audit C22, INV-4).
    if declared in _PARSERS:
        pytest.skip("this build reads that version")
    with pytest.raises(UnsupportedScorecardVersion) as error:
        scorecard_reader(declared)
    assert "intact" in str(error.value)
    # Still a CorruptScorecard, so every existing fail-closed handler keeps working unchanged.
    assert isinstance(error.value, CorruptScorecard)


def test_every_registered_era_dispatches_to_a_reader_that_round_trips() -> None:
    # The dispatch table is the open/closed seam (R-ARCH-5): a future non-additive shape is ADDED
    # beside the era it parses. Every entry must actually read the payload its number claims.
    assert _PARSERS, "a build that can read nothing is a build that serves nothing"
    payload = json.dumps(scorecard_to_dict(_card()))
    assert scorecard_reader(SERDE_SCHEMA_VERSION)(payload) == _card()


@pytest.mark.parametrize("declared", ["1", 1.0, True, None])
def test_a_non_integer_stored_version_fails_closed_rather_than_being_coerced(
    declared: object,
) -> None:
    # SQLite's INTEGER affinity stores '1' and 1.0 happily; int() would launder both into the
    # current era and read a payload under rules it never promised (INV-9).
    with pytest.raises(CorruptScorecard):
        scorecard_reader(declared)


def test_the_rubric_payload_that_predates_the_version_still_opens() -> None:
    # Era 0 is a BARE LIST — every rubric stored before the payload had a version, including the
    # approved ones on a real user's disk. It is read by SHAPE because that is the only marker it
    # has, and that is what let the envelope be introduced without a migration (R-DATA-2).
    rubric = assemble_rubric(must_have_drafts("python"))
    era_0 = json.dumps(requirements_to_dict(rubric)["requirements"])
    assert rubric_from_stored(rubric.version, True, era_0).requirements == rubric.requirements


def test_a_rubric_payload_from_an_era_this_build_does_not_know_is_refused_by_number() -> None:
    # The whole reason to give the payload a version: a future shape is refused by its NUMBER
    # instead of being parsed under today's rules and silently mangled (audit C22).
    rubric = assemble_rubric(must_have_drafts("python"))
    future = requirements_to_dict(rubric) | {"schema_version": RUBRIC_PAYLOAD_VERSION + 1}
    with pytest.raises(CorruptRubric, match="declares"):
        rubric_from_stored(rubric.version, True, json.dumps(future))


@pytest.mark.parametrize(
    ("percent", "accepted"),
    [(50.0, True), (100.0, True), (49.96, True), (49.88, False), (30.0, False)],
)
def test_the_reachability_bound_is_sized_to_the_rounding_it_claims_to_allow(
    percent: float, accepted: bool
) -> None:
    # The bound existed but its TIGHTNESS was unpinned: widening the slack 0.05 -> 50.0 kept the
    # whole suite green, because the only tamper case tested was a 100-point gap. compute_coverage
    # rounds to one decimal, so the slack is half a tenth — a legitimate value may sit 0.05 outside
    # the exact bound, and a value 0.12 outside is not rounding, it is a claim.
    payload = scorecard_to_dict(_card())
    payload["scored"] = [
        {
            "requirement_id": "r1",
            "verdict": "supported",
            "evidence_block_ids": ["B1"],
            "evidence_quotes": ["q"],
        },
        {
            "requirement_id": "r2",
            "verdict": "partial",
            "evidence_block_ids": ["B2"],
            "evidence_quotes": ["q"],
        },
    ]
    payload["coverage"] = {
        "percent": percent,
        "assessed": 2,
        "unassessable": 0,
        "must_have_gap": False,
    }
    if accepted:
        assert scorecard_from_dict(payload).coverage.percent == percent
        return
    with pytest.raises(CorruptScorecard, match="unreachable"):
        scorecard_from_dict(payload)
