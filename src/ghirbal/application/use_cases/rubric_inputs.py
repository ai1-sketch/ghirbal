"""Turn the user's typed criteria into requirement drafts (ADR-0015/0022).

Each non-empty line becomes one TYPED draft — the human wrote it, and authorship IS approval
(INV-8). Untrusted text is stripped of invisibles and blank lines are dropped BEFORE assembly, so a
line of only zero-width characters never becomes a phantom requirement that silently reaches the
model (INV-7).

The two boxes are the same fold with a different category. Until ADR-0022 there was only one, so
EVERYTHING was MUST_HAVE — which is why a JD's own "considered a plus" could sink a candidate.
``compute_coverage`` already scored every requirement and gated only on must-haves; the category was
the missing half, not the maths.
"""

from __future__ import annotations

from ghirbal.domain.cv import strip_invisible
from ghirbal.domain.rubric_assembly import RequirementDraft
from ghirbal.domain.value_objects import RequirementCategory, RubricSource


def _drafts(raw_text: str, category: RequirementCategory) -> tuple[RequirementDraft, ...]:
    lines = (strip_invisible(line).strip() for line in raw_text.splitlines())
    return tuple(RequirementDraft(line, category, RubricSource.TYPED) for line in lines if line)


def must_have_drafts(raw_text: str) -> tuple[RequirementDraft, ...]:
    """Criteria the candidate MUST meet — any one unmet is a gap the human must see (INV-5)."""
    return _drafts(raw_text, RequirementCategory.MUST_HAVE)


def nice_to_have_drafts(raw_text: str) -> tuple[RequirementDraft, ...]:
    """Criteria that COUNT but never gate: they move the percentage, they never fail a candidate."""
    return _drafts(raw_text, RequirementCategory.NICE_TO_HAVE)
