"""The rubric-store port — approval lives on the server, not the client (ADR-0016, INV-8).

A rubric is stored PENDING when assembled; only ``approve`` (reached via an Origin+CSRF-checked
route) flips it, and only an approved rubric can be scored. The client can never assert approval,
so a scripted or drive-by request cannot bypass the human gate (KILL-1).
"""

from __future__ import annotations

from typing import Protocol

from ghirbal.domain.rubric import Rubric
from ghirbal.domain.value_objects import RubricVersion


class RubricStore(Protocol):
    def save(
        self, rubric: Rubric
    ) -> RubricVersion: ...  # store as pending; returns the content-hash version

    def get(self, version: str) -> Rubric | None: ...  # its ``approved`` reflects the stored state

    def approve(self, version: str) -> None: ...  # RubricNotFound if unknown; idempotent
