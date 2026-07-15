"""The inference port — the seam that keeps the model swappable (R-ARCH-2, ADR-0011).

Any local runtime (llama.cpp today; a GPU build or a different model tomorrow) is a
config/adapter change behind this port — never a core edit.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ghirbal.domain.value_objects import ProvenanceTrust


@dataclass(frozen=True)
class InferenceRequest:
    prompt: str
    grammar: str | None = None
    max_tokens: int = 512
    seed: int = 0  # fixed seed for determinism (INV-6)


@dataclass(frozen=True)
class InferenceResult:
    text: str
    model_id: str
    model_sha256: str  # provenance stamped on every result (INV-6)
    # Whether that hash was verified against the served bytes — defaults to the least-trusting state
    # so a backend that doesn't set it can never imply "verified" (INV-6).
    model_trust: ProvenanceTrust = ProvenanceTrust.UNVERIFIED


class InferenceBackend(Protocol):
    """A local model runtime. The model never emits a score (INV-2)."""

    def infer(self, request: InferenceRequest) -> InferenceResult: ...

    def health(self) -> bool: ...
