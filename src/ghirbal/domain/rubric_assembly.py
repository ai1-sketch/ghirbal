"""Assemble one approval-pending Rubric from requirement drafts of >=1 sources (ADR-0015).

A pure fold beside compute_coverage: order (must-have first), assign ids, hash a version, never
approve (INV-8). Deliberately NO dedup — the human approval gate is the dedup surface, and a lossy
key would over-merge distinct requirements (عُمان vs عمّان) or demote a must-have. Add it only when
a real duplicate shows up in use (R-CODE-9).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from ghirbal.domain.errors import EmptyRubric
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import RequirementCategory, RubricSource


@dataclass(frozen=True)
class RequirementDraft:
    """A proposed requirement — no id, no approval; unrepresentable as scorable (R-CODE-2)."""

    text: str
    category: RequirementCategory
    source: RubricSource


def _order_key(draft: RequirementDraft) -> int:
    return 0 if draft.category is RequirementCategory.MUST_HAVE else 1


def _version(requirements: tuple[Requirement, ...]) -> str:
    # Content hash over every field incl. source, so two rubrics compare equal only when identical
    # in what a human approved (INV-6). The \x1f separator can't occur in sanitized text.
    canonical = "\n".join(
        f"{r.id}\x1f{r.text}\x1f{r.category.value}\x1f{r.weight}\x1f{r.source.value}"
        for r in requirements
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def assemble_rubric(drafts: tuple[RequirementDraft, ...]) -> Rubric:
    """Fold drafts into one unapproved Rubric: must-have first, ids R1..Rn, hashed version."""
    if not drafts:
        raise EmptyRubric("no requirements from any source")
    ordered = sorted(drafts, key=_order_key)  # stable: input order preserved within each category
    requirements = tuple(
        Requirement(f"R{i}", d.text, d.category, source=d.source)
        for i, d in enumerate(ordered, start=1)
    )
    return Rubric(requirements, version=_version(requirements), approved=False)
