"""In-memory persistence fakes — for tests and the port contracts.

These are the REFERENCE implementations the contract suite checks the SQLite adapters against, so
anything they accept that a real store rejects is a hole the suite cannot see (R-ARCH-4). They
therefore mirror the sibling stores' concurrency posture (a lock) and their read-time invariants,
rather than being the thinnest thing that passes.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import replace

from ghirbal.domain.errors import CorruptRubric, RubricNotFound
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.rubric_assembly import jd_injection_suspected, rubric_version
from ghirbal.domain.scorecard import Scorecard
from ghirbal.domain.value_objects import RubricVersion, ScorecardId


class InMemoryScorecardRepository:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._store: dict[str, Scorecard] = {}

    def save(self, scorecard: Scorecard) -> ScorecardId:
        # A uuid exactly like SqliteScorecardRepository.save, not a counter: `self._counter += 1`
        # followed by a SECOND read of the same attribute is a read-modify-RE-READ that two threads
        # can interleave into ONE id — forcing the interleave silently lost 2384 of 3600 scorecards
        # (red-team). These fakes back the CONCURRENT batch API tests, and Python 3.14 ships a
        # free-threaded build where the GIL no longer hides it. uuid needs no shared state at all.
        scorecard_id = ScorecardId(uuid.uuid4().hex)  # a fresh row id is born here
        with self._lock:
            self._store[scorecard_id] = scorecard
        return scorecard_id

    def get(self, scorecard_id: str) -> Scorecard | None:
        with self._lock:
            return self._store.get(scorecard_id)

    def delete(self, scorecard_id: str) -> bool:
        # Mirror the sqlite contract: True iff a row existed, idempotent otherwise (the port).
        with self._lock:
            return self._store.pop(scorecard_id, None) is not None


class InMemoryRubricStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._store: dict[str, Rubric] = {}

    def save(self, rubric: Rubric) -> RubricVersion:
        # Idempotent — keep an existing entry (it may already be approved).
        with self._lock:
            self._store.setdefault(rubric.version, rubric)
        return rubric.version

    def get(self, version: str) -> Rubric | None:
        with self._lock:
            rubric = self._store.get(version)
        if rubric is None:
            return None
        # The SAME two read-time invariants SqliteRubricStore enforces via rubric_from_stored, so
        # the two implementations are pinned together instead of merely happening to agree: the
        # version must still be the content hash (INV-6/8), and injection_suspected is DERIVED from
        # the hash-bound jd_context, never taken on faith (INV-4/9). Handing back the stored object
        # verbatim let this fake accept rubrics its sibling refuses (red-team, LSP).
        if rubric_version(rubric.requirements, rubric.jd_context) != version:
            raise CorruptRubric(f"stored rubric {version[:12]} does not hash to its own content")
        return replace(rubric, injection_suspected=jd_injection_suspected(rubric.jd_context))

    def approve(self, version: str) -> None:
        with self._lock:
            rubric = self._store.get(version)
            if rubric is None:
                raise RubricNotFound(version)
            self._store[version] = replace(rubric, approved=True)
