"""Map a rubric's requirements to/from their stored JSON shape (adapter-layer concern).

The stored payload is treated as untrusted at read time (INV-9): a malformed row raises a typed
``CorruptRubric`` rather than crashing the request.
"""

from __future__ import annotations

import json
import math
from typing import Any, cast

from ghirbal.domain.errors import CorruptRubric, DuplicateRequirementIds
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


def rubric_from_stored(version: str, approved: bool, payload_json: str) -> Rubric:
    # json.loads runs INSIDE the guard so a non-JSON row (partial WAL write, hand-edit) becomes a
    # typed CorruptRubric, not an uncaught crash (INV-9 read-time-untrusted). JSONDecodeError is a
    # ValueError subclass; a non-list decode fails on iteration and is caught the same way.
    # DuplicateRequirementIds is raised by Rubric.__post_init__ and is a GhirbalError (not a
    # ValueError), so it must be caught explicitly or a corrupt dup-id payload would escape as an
    # uncontrolled 500 instead of a typed CorruptRubric (core review, INV-9).
    try:
        payload = cast(list[Any], json.loads(payload_json))
        requirements = tuple(_parse_req(cast(dict[str, Any], item)) for item in payload)
        return Rubric(requirements, version, approved)
    except (KeyError, ValueError, TypeError, DuplicateRequirementIds) as exc:
        raise CorruptRubric(str(exc) or "malformed rubric payload") from exc


def _parse_req(item: dict[str, Any]) -> Requirement:
    weight = float(item["weight"])
    if not math.isfinite(weight) or weight < 0:  # fail closed here, not later in RequirementResult
        raise ValueError(f"invalid weight {weight!r}")
    return Requirement(
        str(item["id"]),
        str(item["text"]),
        RequirementCategory(str(item["category"])),
        weight,
        RubricSource(str(item["source"])),
    )
