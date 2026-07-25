"""Map a rubric's requirements to/from their stored JSON shape (adapter-layer concern).

The stored payload is treated as untrusted at read time (INV-9): a malformed row raises a typed
``CorruptRubric`` rather than crashing the request.
"""

from __future__ import annotations

import json
from typing import Any, cast

from ghirbal.domain.errors import CorruptRubric, DuplicateRequirementIds
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.rubric_assembly import jd_injection_suspected, rubric_version
from ghirbal.domain.value_objects import (
    RequirementCategory,
    RequirementId,
    RubricSource,
    RubricVersion,
)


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
        # DERIVE injection_suspected, never trust a stored column. It is the SAME pure function of
        # jd_context used at assembly (``jd_injection_suspected``, the SSOT), and jd_context IS
        # hash-bound below — so a tampered/corrupt row that flipped a stored flag 1->0 (leaving
        # jd_context intact) would otherwise pass the hash check and SILENTLY drop the roster-wide
        # JD-injection review trigger (red-team, INV-4/9). Deriving on read makes the flag as
        # tamper-safe as the content it depends on.
        injection_suspected = jd_injection_suspected(jd_context)
        # The stored version column becomes the rubric's typed version here (row str -> id); the
        # hash recompute below then proves that id actually matches the content (INV-6/8).
        rubric = Rubric(
            requirements, RubricVersion(version), approved, jd_context, injection_suspected
        )
    except (KeyError, ValueError, TypeError, DuplicateRequirementIds) as exc:
        raise CorruptRubric(str(exc) or "malformed rubric payload") from exc
    # The version IS the content hash of (requirements + jd_context); recomputing it verifies THAT
    # content survived the round trip: a field hashed but not persisted, or a row edited after a
    # human approved it, no longer hashes to its version (INV-6/8). `approved` is deliberately
    # MUTABLE server-side state (the /approve endpoint flips it without changing the version), and
    # injection_suspected is DERIVED above from the hash-bound jd_context — so neither needs to be
    # in the hash to be tamper-safe (which is why the hash is not a "total" check of every column).
    if rubric_version(requirements, jd_context) != version:
        raise CorruptRubric(f"stored rubric {version[:12]} does not hash to its own content")
    return rubric


def _parse_req(item: dict[str, Any]) -> Requirement:
    # Untrusted stored JSON -> domain (INV-9): every field is TYPE-CHECKED before construction, the
    # same strict posture the sibling serde.py takes (H-2). A tampered `"weight": true` or an int id
    # must fail closed to CorruptRubric, not be laundered by str()/float() coercion (a `true` weight
    # would otherwise pass the content-hash check when it lands on a value-1.0 requirement). The
    # weight's finite/non-negative invariant is still owned ONCE by Requirement.__post_init__
    # (R-CODE-2, validate-once) — a bad number raises ValueError there, caught as CorruptRubric.
    return Requirement(
        RequirementId(_req_str(item, "id")),
        _req_str(item, "text"),
        RequirementCategory(_req_str(item, "category")),
        _req_number(item, "weight"),
        RubricSource(_req_str(item, "source")),
    )


def _req_str(item: dict[str, Any], key: str) -> str:
    raw = item[key]
    if not isinstance(raw, str):
        raise TypeError(f"{key} must be a string")
    return raw


def _req_number(item: dict[str, Any], key: str) -> float:
    # bool is an int subclass — a stored JSON `true` would otherwise slip through as 1.0 (INV-9).
    raw = item[key]
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        raise TypeError(f"{key} must be a number")
    return float(raw)
