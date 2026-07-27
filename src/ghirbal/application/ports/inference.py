"""The inference port — the seam that keeps the model swappable (R-ARCH-2, ADR-0011).

Any local runtime (llama.cpp today; a GPU build or a different model tomorrow) is a
config/adapter change behind this port — never a core edit.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from ghirbal.domain.value_objects import ProvenanceTrust


class StopReason(Enum):
    """Why generation stopped — the difference between a whole answer and a cut one (INV-4).

    A runtime concern, so it lives on the port, not in the domain: it never reaches a scorecard.
    Today a cut answer is caught only by ACCIDENT (the grammar forces EOS, so a cut JSON fails to
    parse). An unparsed free-generation phase (ADR-0022) has no such accident, so the reason a
    generation ended must be a first-class fact the backend reports.
    """

    COMPLETE = "complete"  # the model stopped on its own — EOS, or the grammar was satisfied
    TRUNCATED = "truncated"  # it hit a ceiling (token budget / context) — the text may be cut
    UNKNOWN = "unknown"  # the backend did not say — we CANNOT claim the text is whole


@dataclass(frozen=True)
class InferenceRequest:
    prompt: str
    grammar: str | None = None
    max_tokens: int = 512
    seed: int = 0  # fixed seed for determinism (INV-6)
    # Strings that end generation the moment the model emits one. Used by the ungrammared reasoning
    # pass to stop AT the notes fence — a small model left unbounded rambles on and echoes the whole
    # template, hitting the token ceiling and reporting TRUNCATED even after reasoning correctly.
    stop: tuple[str, ...] = ()
    # May the runtime reuse a cached KV prefix from a PRIOR request sharing this prefix? True
    # (default) keeps the scoring path. The wrong-box classifiers set it False so the verdict is a
    # function of the INPUT ALONE, not request history — INV-6 (same inputs = same outputs) held by
    # construction. Measured (ADR-0023 F6): stable either way on this model (cf. ADR-0022 §10) — the
    # honest reason is history-independence, not an observed flip; a one-shot classify gains nothing
    # from prefix reuse, so False costs nothing. Not, alone, bitwise determinism across hardware.
    cache_prompt: bool = True


@dataclass(frozen=True)
class InferenceResult:
    text: str
    model_id: str
    model_sha256: str  # provenance stamped on every result (INV-6)
    # Whether that hash was verified against the served bytes — defaults to the least-trusting state
    # so a backend that doesn't set it can never imply "verified" (INV-6).
    model_trust: ProvenanceTrust = ProvenanceTrust.UNVERIFIED
    # Why generation stopped. Defaults to UNKNOWN, NOT COMPLETE: a backend that stays silent must
    # never be read as "this answer is whole" — that would fail OPEN (INV-4). Same reasoning as
    # model_trust above: silence is the least-trusting state, never the most.
    stop_reason: StopReason = StopReason.UNKNOWN
    # Runtime facts that can move verdicts. Unknown is deliberately least-informative: a backend
    # that cannot identify its quantization/build must never imply the configured defaults ran.
    model_quantization: str = "unknown"
    llama_cpp_build: str = "unknown"


class InferenceBackend(Protocol):
    """A local model runtime. The model never emits a score (INV-2)."""

    def infer(self, request: InferenceRequest) -> InferenceResult: ...

    def health(self) -> bool: ...
