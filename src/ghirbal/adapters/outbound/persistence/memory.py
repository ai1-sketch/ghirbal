"""An in-memory scorecard repository — the fake for tests and the port contract."""

from __future__ import annotations

from ghirbal.domain.scorecard import Scorecard


class InMemoryScorecardRepository:
    def __init__(self) -> None:
        self._store: dict[str, Scorecard] = {}
        self._counter = 0

    def save(self, scorecard: Scorecard) -> str:
        self._counter += 1
        scorecard_id = f"mem-{self._counter}"
        self._store[scorecard_id] = scorecard
        return scorecard_id

    def get(self, scorecard_id: str) -> Scorecard | None:
        return self._store.get(scorecard_id)
