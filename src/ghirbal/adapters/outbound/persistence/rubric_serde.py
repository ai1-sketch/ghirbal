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

# Version of THIS payload shape — the sibling of serde.SERDE_SCHEMA_VERSION, and the thing the
# rubric payload had NONE of. The scorecards table carries a schema_version column; the rubrics
# table carries no version anywhere, and ``_parse_req`` indexes all five requirement keys strictly,
# so a non-additive requirement-shape change would have un-opened every stored rubric at once — with
# no gate, no era marker and nothing to dispatch on. What that destroys is the ``approved`` flag,
# which lives only in that row: the human approval INV-8 refuses to score without (audit C22).
# Carried INSIDE the payload rather than in a column, because the shape it versions is the payload's
# and a column would cost a migration to say the same thing. Not part of the content hash: the
# version identifies the ENCODING, and re-encoding identical requirements must not invalidate a
# human's approval (ADR-0016).
RUBRIC_PAYLOAD_VERSION = 1


def requirements_to_dict(rubric: Rubric) -> dict[str, Any]:
    return {
        "schema_version": RUBRIC_PAYLOAD_VERSION,
        "requirements": [
            {
                "id": r.id,
                "text": r.text,
                "category": r.category.value,
                "weight": r.weight,
                "source": r.source.value,
            }
            for r in rubric.requirements
        ],
    }


def _requirement_items(payload: object) -> list[Any]:
    """The requirement list, whichever era wrote it (R-DATA-2, audit C22).

    Era 0 is a BARE LIST — every rubric stored before the payload had a version, including the
    approved ones on a real user's disk. It is read by SHAPE because that is the only marker it has,
    and it is the reason the envelope could be introduced at all without a migration. Era 1 onward
    declares itself, and an era this build does not know is refused by NUMBER rather than misread
    under today's rules.
    """
    if isinstance(payload, list):
        return cast(list[Any], payload)
    if not isinstance(payload, dict):
        raise TypeError("rubric payload must be an object or a list of requirements")
    envelope = cast(dict[str, Any], payload)
    version = envelope.get("schema_version")
    if version != RUBRIC_PAYLOAD_VERSION:
        raise ValueError(
            f"this build reads rubric payload version {RUBRIC_PAYLOAD_VERSION}, and this row "
            f"declares {version!r}"
        )
    items = envelope["requirements"]
    if not isinstance(items, list):
        raise TypeError("rubric payload requirements must be a list")
    return cast(list[Any], items)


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
        items = _requirement_items(json.loads(payload_json))
        requirements = tuple(_parse_req(cast(dict[str, Any], item)) for item in items)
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
