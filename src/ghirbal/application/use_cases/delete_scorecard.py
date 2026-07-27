"""Use-case: delete a stored scorecard — the concrete PII-erasure operation (F004/F037).

Scorecards are otherwise append-only (R-DATA-2), but a recruiter must be able to erase a
candidate's data on request: the stored payload holds the evidence quotes lifted from the CV, so
this is real CV-PII deletion (R-PII-1), the local/offline privacy promise made actionable
(docs/data-lifecycle.md). One deletion path, behind the repository port (R-ARCH-6): the HTTP layer
stays free of persistence detail and answers 204 vs 404 from the boolean.
"""

from __future__ import annotations

from ghirbal.application.ports.repository import ScorecardRepository


def delete_scorecard(scorecard_id: str, repo: ScorecardRepository) -> bool:
    """Erase the scorecard, returning True iff a row existed (False -> the caller answers 404).

    A storage fault surfaces as the typed PersistenceError the port raises, never a raw leak
    (R-ARCH-2); this use-case adds no logic of its own beyond naming the single deletion path.
    """
    return repo.delete(scorecard_id)
