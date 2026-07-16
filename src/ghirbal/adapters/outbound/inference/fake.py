"""A deterministic fake inference backend — the reference adapter for the port.

Implements ``InferenceBackend`` (R-ARCH-2) with canned output. Doubles as a
no-model demo/offline mode and as the target for the port's contract tests
(R-ARCH-4). It never touches a model or the network (INV-1).
"""

from __future__ import annotations

from ghirbal.application.ports.inference import InferenceRequest, InferenceResult, StopReason
from ghirbal.domain.value_objects import ZERO_SHA256, ProvenanceTrust


class FakeInferenceBackend:
    def __init__(self, canned_text: str = "{}") -> None:
        self._canned_text = canned_text

    def infer(self, request: InferenceRequest) -> InferenceResult:
        _ = request  # deterministic: canned output regardless of the request
        # No real model: zero hash, explicitly UNVERIFIED — its scorecards can't imply provenance.
        # COMPLETE is honest here (not a fail-open shortcut): canned text is never cut mid-answer.
        return InferenceResult(
            text=self._canned_text,
            model_id="fake",
            model_sha256=ZERO_SHA256,
            model_trust=ProvenanceTrust.UNVERIFIED,
            stop_reason=StopReason.COMPLETE,
        )

    def health(self) -> bool:
        return True
