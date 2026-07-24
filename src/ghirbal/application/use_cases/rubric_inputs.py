"""Turn the criteria boxes into requirement drafts, tagging each line's PROVENANCE (ADR-0015).

Each non-empty line becomes one draft. Authorship is still approval (INV-8): the human edits both
boxes and approves at the gate before anything is scored. The provenance tag is an ADDITIONAL trust
signal on top of that — never a gate, never read by scoring (scoring stays origin-blind, INV-8):

- A line whose text is byte-identical (after the invisible/whitespace strip both sides share) to a
  line the MODEL drafted from the JD is ``JD_EXTRACTED`` — the approval gate badges it "from the JD,
  review it" so the recruiter scrutinises machine-authored text (ADR-0015: model-extracted criteria
  are machine-authored). Provenance is about TEXT origin, so it is matched against the UNION of both
  suggested boxes: a suggested line the human PROMOTED from nice to must is still model-authored.
- Every other line — hand-typed, or a suggestion the human edited — is ``TYPED``: the human authored
  those words. An edit (any byte) flips a line to TYPED, the safe direction (claims LESS AI origin,
  never more).

Untrusted text is stripped of invisibles and blank lines are dropped BEFORE assembly, so a line of
only zero-width characters never becomes a phantom requirement that silently reaches the model
(INV-7). The same strip is applied to the suggested baseline so a verbatim line matches.

The two boxes are the same fold with a different category. Until ADR-0022 there was only one, so
EVERYTHING was MUST_HAVE — which is why a JD's own "considered a plus" could sink a candidate.
``compute_coverage`` already scored every requirement and gated only on must-haves; the category was
the missing half, not the maths.
"""

from __future__ import annotations

from ghirbal.domain.errors import ResourceLimitExceeded
from ghirbal.domain.limits import MAX_REQUIREMENTS
from ghirbal.domain.rubric_assembly import RequirementDraft
from ghirbal.domain.untrusted_text import strip_invisible
from ghirbal.domain.value_objects import RequirementCategory, RubricSource


def suggested_lines(suggested_text: str) -> frozenset[str]:
    """The provenance baseline: the stripped, non-blank lines the model drafted.

    One string — the caller joins both suggestion boxes with a newline (provenance matches against
    their UNION, so a line drafted into either box counts). Stripped exactly as ``_drafts`` strips a
    line, so a suggestion kept verbatim matches even through a zero-width char. Empty (typed from
    scratch) yields the empty set, so every line is ``TYPED`` — unchanged from pre-ADR-0015.
    """
    return frozenset(
        stripped
        for line in suggested_text.splitlines()
        if (stripped := strip_invisible(line).strip())
    )


def enforce_requirement_budget(*raw_texts: str) -> None:
    """Cheap HTTP preflight using the same line normalization as draft construction (R-SEC-2)."""
    count = 0
    for raw_text in raw_texts:
        for line in raw_text.splitlines():
            if strip_invisible(line).strip():
                count += 1
                if count > MAX_REQUIREMENTS:
                    raise ResourceLimitExceeded(
                        f"{count} requirements exceeds the {MAX_REQUIREMENTS}-requirement budget"
                    )


def _drafts(
    raw_text: str, category: RequirementCategory, suggested: frozenset[str]
) -> tuple[RequirementDraft, ...]:
    drafts: list[RequirementDraft] = []
    for line in raw_text.splitlines():
        stripped = strip_invisible(line).strip()
        if not stripped:
            continue  # blank / invisible-only line — never a phantom requirement (INV-7)
        source = RubricSource.JD_EXTRACTED if stripped in suggested else RubricSource.TYPED
        drafts.append(RequirementDraft(stripped, category, source))
    return tuple(drafts)


def must_have_drafts(
    raw_text: str, suggested: frozenset[str] = frozenset()
) -> tuple[RequirementDraft, ...]:
    """Criteria the candidate MUST meet — any one unmet is a gap the human must see (INV-5)."""
    return _drafts(raw_text, RequirementCategory.MUST_HAVE, suggested)


def nice_to_have_drafts(
    raw_text: str, suggested: frozenset[str] = frozenset()
) -> tuple[RequirementDraft, ...]:
    """Criteria that COUNT but never gate: they move the percentage, they never fail a candidate."""
    return _drafts(raw_text, RequirementCategory.NICE_TO_HAVE, suggested)
