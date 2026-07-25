"""In-memory persistence fakes — for tests and the port contracts."""

from __future__ import annotations

from dataclasses import replace

from ghirbal.domain.errors import RubricNotFound
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.scorecard import Scorecard
from ghirbal.domain.value_objects import RubricVersion, ScorecardId


class InMemoryScorecardRepository:
    def __init__(self) -> None:
        self._store: dict[str, Scorecard] = {}
        self._counter = 0

    def save(self, scorecard: Scorecard) -> ScorecardId:
        self._counter += 1
        scorecard_id = ScorecardId(f"mem-{self._counter}")  # a fresh row id is born here
        self._store[scorecard_id] = scorecard
        return scorecard_id

    def get(self, scorecard_id: str) -> Scorecard | None:
        return self._store.get(scorecard_id)

    def delete(self, scorecard_id: str) -> bool:
        # Mirror the sqlite contract: True iff a row existed, idempotent otherwise (the port).
        return self._store.pop(scorecard_id, None) is not None


class InMemoryRubricStore:
    def __init__(self) -> None:
        self._store: dict[str, Rubric] = {}

    def save(self, rubric: Rubric) -> RubricVersion:
        # Idempotent — keep an existing entry (it may already be approved).
        self._store.setdefault(rubric.version, rubric)
        return rubric.version

    def get(self, version: str) -> Rubric | None:
        return self._store.get(version)

    def approve(self, version: str) -> None:
        rubric = self._store.get(version)
        if rubric is None:
            raise RubricNotFound(version)
        self._store[version] = replace(rubric, approved=True)
