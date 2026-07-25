"""Ground a claiming verdict in its OWN evidence — an independent check of the one thing an
injection can still steal (ADR-0027).

INV-2 puts the number out of the model's reach and INV-3 re-fetches the evidence text from validated
block ids, so a poisoned CV cannot forge a score or a quote. What it CAN still do is flip the
verdict: make the judge say ``supported`` for a block that does not support the requirement. This
asks a model with no instruction surface (the entailment port) the narrow question the judge was
supposed to answer: does this block's own text actually entail this requirement?

A disagreement NEVER changes a verdict or a number — it routes the candidate to human review
(INV-4/5). A check that cannot run does the same; a deliberate UNKNOWN abstention does nothing, so
the checker's normal low-confidence volume does not flood review. This is a signal, not a judge.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ghirbal.application.ports.entailment import (
    Entailment,
    EntailmentChecker,
    EntailmentRequest,
)
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.scorecard import ScoredRequirement
from ghirbal.domain.value_objects import RequirementId, Verdict

# Only verdicts that CLAIM the CV shows the requirement can be ungrounded in the dangerous
# direction: they are what raises coverage. ``contradicted`` also cites a block, but an attacker
# gains nothing by forcing one, so checking it would add noise without closing a risk.
_CLAIMING = frozenset({Verdict.SUPPORTED, Verdict.PARTIAL})


@dataclass(frozen=True)
class GroundingFindings:
    """Claiming requirements that disagreed with grounding or could not be checked."""

    ungrounded_requirement_ids: tuple[RequirementId, ...]
    errored_requirement_ids: tuple[RequirementId, ...]


def grounding_findings(
    scored: Sequence[ScoredRequirement],
    rubric: Rubric,
    checker: EntailmentChecker | None,
) -> GroundingFindings:
    """Separate active disagreements from checks that could not run.

    Absence of a checker is not evidence of grounding: with no backend this returns nothing and the
    scorecard is what it was — the check can only ever ADD a review, never remove one.
    """
    if checker is None:
        return GroundingFindings((), ())
    requirement_text = {r.id: r.text for r in rubric.requirements}
    ungrounded: list[RequirementId] = []
    errored: list[RequirementId] = []
    for item in scored:
        if item.verdict not in _CLAIMING or not item.evidence_quotes:
            continue
        hypothesis = requirement_text.get(item.requirement_id, "")
        if not hypothesis.strip():
            continue
        request = EntailmentRequest(
            premise=" ".join(item.evidence_quotes),  # the applicant's real words (INV-3)
            hypothesis=hypothesis,
        )
        verdict = checker.check(request).verdict
        if verdict is Entailment.NOT_ENTAILED:
            ungrounded.append(item.requirement_id)
        elif verdict is Entailment.ERROR:
            errored.append(item.requirement_id)
    return GroundingFindings(tuple(ungrounded), tuple(errored))


def ungrounded_requirement_ids(
    scored: Sequence[ScoredRequirement],
    rubric: Rubric,
    checker: EntailmentChecker | None,
) -> tuple[RequirementId, ...]:
    """Ids whose claiming verdict its own cited text actively fails to support."""
    return grounding_findings(scored, rubric, checker).ungrounded_requirement_ids
