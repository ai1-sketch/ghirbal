"""Map a rubric's requirements to/from their stored JSON shape (adapter-layer concern).

The stored payload is treated as untrusted at read time (INV-9): a malformed row raises a typed
``CorruptRubric`` rather than crashing the request.
"""

from __future__ import annotations

from typing import Any, cast

from ghirbal.domain.errors import CorruptRubric
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import RequirementCategory, RubricSource


def requirements_to_dict(rubric: Rubric) -> list[dict[str, Any]]:
    return [
        {
            "id": r.id,
            "text": r.text,
            "category": r.category.value,
            "weight": r.weight,
            "source": r.source.value,
        }
        for r in rubric.requirements
    ]


def rubric_from_stored(version: str, approved: bool, payload: list[Any]) -> Rubric:
    try:
        requirements = tuple(_parse_req(cast(dict[str, Any], item)) for item in payload)
        return Rubric(requirements, version, approved)
    except (KeyError, ValueError, TypeError) as exc:
        raise CorruptRubric(str(exc) or "malformed rubric payload") from exc


def _parse_req(item: dict[str, Any]) -> Requirement:
    return Requirement(
        str(item["id"]),
        str(item["text"]),
        RequirementCategory(str(item["category"])),
        float(item["weight"]),
        RubricSource(str(item["source"])),
    )
