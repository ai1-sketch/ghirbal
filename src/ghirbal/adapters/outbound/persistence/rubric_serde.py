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
from ghirbal.domain.rubric_assembly import rubric_version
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


def rubric_from_stored(
    version: str,
    approved: bool,
    payload_json: str,
    jd_context: str = "",
    injection_suspected: bool = False,
) -> Rubric:
    # json.loads runs INSIDE the guard so a non-JSON row (partial WAL write, hand-edit) becomes a
    # typed CorruptRubric, not an uncaught crash (INV-9 read-time-untrusted). JSONDecodeError is a
    # ValueError subclass; a non-list decode fails on iteration and is caught the same way.
    # DuplicateRequirementIds is raised by Rubric.__post_init__ and is a GhirbalError (not a
    # ValueError), so it must be caught explicitly or a corrupt dup-id payload would escape as an
    # uncontrolled 500 instead of a typed CorruptRubric (core review, INV-9).
    try:
        payload = cast(list[Any], json.loads(payload_json))
        requirements = tuple(_parse_req(cast(dict[str, Any], item)) for item in payload)
        rubric = Rubric(requirements, version, approved, jd_context, injection_suspected)
    except (KeyError, ValueError, TypeError, DuplicateRequirementIds) as exc:
        raise CorruptRubric(str(exc) or "malformed rubric payload") from exc
    # The version IS the content hash, so recomputing it from what we just loaded is a total check
    # on the round trip. It closes two holes at once:
    #   - a field that is hashed but NOT persisted comes back as a rubric whose version promises
    #     inputs it does not carry — scoring would then run against something else entirely (INV-6);
    #   - a row edited AFTER a human approved it no longer hashes to its version, so approval is
    #     bound to exact content and cannot be widened behind the human's back (INV-8).
    if rubric_version(requirements, jd_context) != version:
        raise CorruptRubric(f"stored rubric {version[:12]} does not hash to its own content")
    return rubric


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
