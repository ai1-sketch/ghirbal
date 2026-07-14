"""The human-approved, versioned rubric a CV is scored against (INV-8)."""

from __future__ import annotations

from dataclasses import dataclass

from ghirbal.domain.value_objects import RequirementCategory


@dataclass(frozen=True)
class Requirement:
    id: str
    text: str
    category: RequirementCategory
    weight: float = 1.0


@dataclass(frozen=True)
class Rubric:
    requirements: tuple[Requirement, ...]
    version: str
    approved: bool = False  # scoring refuses to run until a human approves (INV-8)
