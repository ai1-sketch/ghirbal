"""The rubric serde fails closed on a corrupt/hostile stored row (INV-9, C1-C7 red team)."""

from __future__ import annotations

import json

import pytest

from ghirbal.adapters.outbound.persistence.rubric_serde import rubric_from_stored
from ghirbal.domain.errors import CorruptRubric


def _payload(**over: object) -> str:
    req = {"id": "R1", "text": "python", "category": "must_have", "weight": 1.0, "source": "typed"}
    req.update(over)
    return json.dumps([req])


def test_round_trip_ok() -> None:
    rubric = rubric_from_stored("v1", True, _payload())
    assert rubric.approved is True
    assert rubric.requirements[0].text == "python"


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
