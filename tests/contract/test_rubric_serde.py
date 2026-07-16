"""The rubric serde fails closed on a corrupt/hostile stored row (INV-9, C1-C7 red team).

A rubric's version IS the hash of its content, so the read path recomputes it. That single check
closes two holes at once: a field that is hashed but never persisted (ADR-0022 red-team HIGH), and a
row edited AFTER a human approved it (INV-8 — approval is bound to exact content).
"""

from __future__ import annotations

import json

import pytest

from ghirbal.adapters.outbound.persistence.rubric_serde import (
    requirements_to_dict,
    rubric_from_stored,
)
from ghirbal.application.use_cases.rubric_inputs import must_have_drafts
from ghirbal.domain.errors import CorruptRubric
from ghirbal.domain.rubric_assembly import assemble_rubric


def _stored(jd: str = "") -> tuple[str, str, str]:
    """One rubric exactly as the store holds it: (version, payload_json, jd_context)."""
    rubric = assemble_rubric(must_have_drafts("python"), jd)
    return rubric.version, json.dumps(requirements_to_dict(rubric)), rubric.jd_context


def _payload(**over: object) -> str:
    req = {"id": "R1", "text": "python", "category": "must_have", "weight": 1.0, "source": "typed"}
    req.update(over)
    return json.dumps([req])


def test_round_trip_ok() -> None:
    version, payload, jd = _stored()
    rubric = rubric_from_stored(version, True, payload, jd)
    assert rubric.approved is True
    assert rubric.requirements[0].text == "python"


def test_jd_context_survives_the_round_trip() -> None:
    # The whole point of the version check: scoring must never run without the JD the version
    # promises. Before ADR-0022 this field existed in the domain and evaporated in the store.
    version, payload, jd = _stored("نبحث عن مطور ذكاء اصطناعي")
    rubric = rubric_from_stored(version, True, payload, jd)
    assert rubric.jd_context == "نبحث عن مطور ذكاء اصطناعي"


def test_a_hashed_field_that_was_not_persisted_fails_closed() -> None:
    # The red-team's HIGH, now unrepresentable: drop jd_context on the way back and the rubric no
    # longer hashes to its own version, so it can never be scored against (INV-6).
    version, payload, _ = _stored("we are hiring an AI developer")
    with pytest.raises(CorruptRubric):
        rubric_from_stored(version, True, payload, jd_context="")


def test_a_row_edited_after_approval_fails_closed() -> None:
    # INV-8: approval is bound to EXACT content. Widening an approved rubric in the DB cannot be
    # laundered past the human gate — the version stops hashing to the content.
    version, payload, jd = _stored()
    with pytest.raises(CorruptRubric):
        rubric_from_stored(version, True, payload.replace("python", "anything at all"), jd)


def test_an_absent_jd_hashes_as_it_always_did() -> None:
    # The field is additive: a rubric with no JD must keep the version it had before ADR-0022, or
    # every already-approved rubric would silently become corrupt on upgrade.
    no_jd = assemble_rubric(must_have_drafts("python"))
    assert rubric_from_stored(no_jd.version, True, json.dumps(requirements_to_dict(no_jd))).version


def test_non_json_fails_closed() -> None:
    with pytest.raises(CorruptRubric):
        rubric_from_stored("v1", True, "{not valid json")


def test_non_list_json_fails_closed() -> None:
    with pytest.raises(CorruptRubric):
        rubric_from_stored("v1", True, "42")


@pytest.mark.parametrize("bad", [-1.0, float("nan"), float("inf")])
def test_bad_weight_fails_closed(bad: float) -> None:
    with pytest.raises(CorruptRubric):
        rubric_from_stored("v1", True, _payload(weight=bad))


def test_bad_category_fails_closed() -> None:
    with pytest.raises(CorruptRubric):
        rubric_from_stored("v1", True, _payload(category="nonsense"))


def test_duplicate_requirement_ids_fails_closed() -> None:
    # Rubric.__post_init__ raises DuplicateRequirementIds (a GhirbalError, not ValueError); a
    # dup-id row must still fail closed to CorruptRubric, not escape as a 500 (core review, INV-9).
    req = {"id": "R1", "text": "python", "category": "must_have", "weight": 1.0, "source": "typed"}
    with pytest.raises(CorruptRubric):
        rubric_from_stored("v1", True, json.dumps([req, {**req, "text": "java"}]))
