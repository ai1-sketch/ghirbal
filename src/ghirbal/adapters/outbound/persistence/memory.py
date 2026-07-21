"""In-memory persistence fakes — for tests and the port contracts."""

from __future__ import annotations

from dataclasses import replace

from ghirbal.adapters.outbound.persistence.connection import LOCAL_OWNER
from ghirbal.domain.errors import RubricNotFound
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.scorecard import Scorecard


class InMemoryScorecardRepository:
    def __init__(self, *, owner_key: str = LOCAL_OWNER) -> None:
        self._store: dict[str, Scorecard] = {}
        self._counter = 0

    def save(self, scorecard: Scorecard) -> str:
        self._counter += 1
        scorecard_id = f"mem-{self._counter}"
        self._store[scorecard_id] = scorecard
        return scorecard_id

    def get(self, scorecard_id: str) -> Scorecard | None:
        return self._store.get(scorecard_id)


class InMemoryRubricStore:
    def __init__(self, *, owner_key: str = LOCAL_OWNER) -> None:
        self._store: dict[str, Rubric] = {}

    def save(self, rubric: Rubric) -> str:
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
