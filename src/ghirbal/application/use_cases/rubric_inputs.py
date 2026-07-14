"""Turn the user's typed must-have text into requirement drafts (ADR-0015).

Each non-empty line becomes one MUST_HAVE, TYPED draft. Untrusted text is stripped of invisibles and
blank lines are dropped BEFORE assembly, so a line of only zero-width characters never becomes a
phantom requirement that silently reaches the model (INV-7).
"""

from __future__ import annotations

from ghirbal.domain.cv import strip_invisible
from ghirbal.domain.rubric_assembly import RequirementDraft
from ghirbal.domain.value_objects import RequirementCategory, RubricSource


def must_have_drafts(raw_text: str) -> tuple[RequirementDraft, ...]:
    lines = (strip_invisible(line).strip() for line in raw_text.splitlines())
    return tuple(
        RequirementDraft(line, RequirementCategory.MUST_HAVE, RubricSource.TYPED)
        for line in lines
        if line
    )
