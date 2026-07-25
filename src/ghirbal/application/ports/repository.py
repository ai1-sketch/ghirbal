"""The scorecard-repository port — persistence behind a seam (R-ARCH-2).

Scorecards are append-only and immutable once stored (R-DATA-2): saving returns a
new id; there is no update. Deletion is the ONE mutation exception — a recruiter must be able to
erase a candidate's data (its evidence quotes are CV PII, R-PII-1), the local/offline privacy
promise made actionable (docs/data-lifecycle.md, F004/F037).
"""

from __future__ import annotations

from typing import Protocol

from ghirbal.domain.scorecard import Scorecard
from ghirbal.domain.value_objects import ScorecardId


class ScorecardRepository(Protocol):
    def save(self, scorecard: Scorecard) -> ScorecardId: ...

    def get(self, scorecard_id: str) -> Scorecard | None: ...

    def delete(self, scorecard_id: str) -> bool:
        """Erase the scorecard; return True iff a row existed (False lets the caller answer 404).

        Idempotent — deleting an absent/already-deleted id is a no-op that returns False, never an
        error. A storage fault surfaces as the typed PersistenceError the port raises (R-ARCH-2).
        """
        ...
