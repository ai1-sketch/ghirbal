"""The scorecard-repository port — persistence behind a seam (R-ARCH-2).

Scorecards are append-only and immutable once stored (R-DATA-2): saving returns a
new id; there is no update.
"""

from __future__ import annotations

from typing import Protocol

from ghirbal.domain.scorecard import Scorecard


class ScorecardRepository(Protocol):
    def save(self, scorecard: Scorecard) -> str: ...

    def get(self, scorecard_id: str) -> Scorecard | None: ...
