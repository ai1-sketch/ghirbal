"""Rubric assembly: order, ids, never-approved, deterministic version, fail-closed (ADR-0015)."""

from __future__ import annotations

import pytest

from ghirbal.application.use_cases.rubric_inputs import must_have_drafts
from ghirbal.domain.errors import EmptyRubric
from ghirbal.domain.rubric_assembly import RequirementDraft, assemble_rubric
from ghirbal.domain.value_objects import RequirementCategory, RubricSource


def _draft(
    text: str,
    category: RequirementCategory = RequirementCategory.MUST_HAVE,
    source: RubricSource = RubricSource.TYPED,
) -> RequirementDraft:
    return RequirementDraft(text, category, source)


def test_must_haves_ordered_first_then_nice_stable_within() -> None:
    drafts = (
        _draft("nice1", RequirementCategory.NICE_TO_HAVE),
        _draft("must1", RequirementCategory.MUST_HAVE),
        _draft("nice2", RequirementCategory.NICE_TO_HAVE),
        _draft("must2", RequirementCategory.MUST_HAVE),
    )
    assert [r.text for r in assemble_rubric(drafts).requirements] == [
        "must1",
        "must2",
        "nice1",
        "nice2",
    ]


def test_ids_assigned_r1_to_rn() -> None:
    rubric = assemble_rubric((_draft("a"), _draft("b"), _draft("c")))
    assert [r.id for r in rubric.requirements] == ["R1", "R2", "R3"]


def test_assembly_never_approves() -> None:
    assert assemble_rubric((_draft("a"),)).approved is False  # INV-8: only the human approves


def test_source_is_carried_onto_the_requirement() -> None:
    rubric = assemble_rubric((_draft("a", source=RubricSource.JD_EXTRACTED),))
    assert rubric.requirements[0].source is RubricSource.JD_EXTRACTED


def test_version_is_deterministic_and_content_sensitive() -> None:
    a = assemble_rubric((_draft("a"), _draft("b")))
    b = assemble_rubric((_draft("a"), _draft("b")))
    c = assemble_rubric((_draft("a"), _draft("different")))
    assert a.version == b.version
    assert a.version != c.version


def test_empty_drafts_fail_closed() -> None:
    with pytest.raises(EmptyRubric):
        assemble_rubric(())


def test_typed_lines_become_must_have_typed_drafts() -> None:
    drafts = must_have_drafts("5 years Python\nUAE driving license")
    assert [d.text for d in drafts] == ["5 years Python", "UAE driving license"]
    assert all(d.category is RequirementCategory.MUST_HAVE for d in drafts)
    assert all(d.source is RubricSource.TYPED for d in drafts)


def test_blank_and_invisible_only_lines_are_dropped_before_assembly() -> None:
    raw = chr(10).join(["real", "", "   ", chr(0x200B) * 2, "also real"])
    drafts = must_have_drafts(raw)
    assert [d.text for d in drafts] == ["real", "also real"]  # no phantom empty requirement
