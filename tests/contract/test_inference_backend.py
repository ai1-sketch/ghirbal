"""Contract suite for the InferenceBackend port — every adapter must pass it (R-ARCH-4).

When a real llama.cpp adapter is added, append it to ``_backends()`` and it must
satisfy the same behavioral contract without any other test changing.
"""

from __future__ import annotations

import pytest

from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.application.ports.inference import InferenceBackend, InferenceRequest
from ghirbal.domain.value_objects import ProvenanceTrust


def _backends() -> list[InferenceBackend]:
    return [FakeInferenceBackend(canned_text='{"ok": true}')]


@pytest.fixture(params=_backends(), ids=lambda b: type(b).__name__)
def backend(request: pytest.FixtureRequest) -> InferenceBackend:
    return request.param


def test_infer_returns_result_with_provenance(backend: InferenceBackend) -> None:
    result = backend.infer(InferenceRequest(prompt="hello", seed=0))
    assert isinstance(result.text, str)
    assert result.model_id
    assert len(result.model_sha256) == 64  # provenance is stamped on every result (INV-6)
    # A no-model fake must never imply a verified hash (INV-6): its trust is explicitly UNVERIFIED.
    assert result.model_trust is ProvenanceTrust.UNVERIFIED


def test_health_is_boolean(backend: InferenceBackend) -> None:
    assert isinstance(backend.health(), bool)
