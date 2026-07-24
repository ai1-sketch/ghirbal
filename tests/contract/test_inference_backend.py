"""Contract suite for the InferenceBackend port — every adapter must pass it (R-ARCH-4).

Parametrized over the fake AND the real ``LlamaCppBackend`` driven by a canned
``httpx.MockTransport`` (the same offline machinery the bespoke llama.cpp suite uses): the real
adapter runs its true infer / health code path with no model and no network (INV-1), so it must
honor the SAME behavioral contract as the fake. The live-server path stays where it can actually
run — the opt-in golden/classifier evals the harness allowlists for the real environment — never
in this hermetic suite.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

import httpx
import pytest

from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.inference.llamacpp import LlamaCppBackend
from ghirbal.application.ports.inference import InferenceBackend, InferenceRequest
from ghirbal.domain.value_objects import ProvenanceTrust

_Handler = Callable[[httpx.Request], httpx.Response]


def _ok_handler(request: httpx.Request) -> httpx.Response:
    # Canned, deterministic: /health is up, /completion returns valid content. No socket opens —
    # MockTransport short-circuits httpx before the network (INV-1 holds without a loopback guard).
    if request.url.path == "/health":
        return httpx.Response(200)
    return httpx.Response(200, json={"content": '{"ok": true}'})


def _llamacpp(handler: _Handler) -> LlamaCppBackend:
    # The backend always builds its own trust_env=False client; a test injects only the transport,
    # never a whole client — so INV-1 is structural. trust defaults to UNVERIFIED (INV-6).
    return LlamaCppBackend(
        "http://127.0.0.1:9999",
        "gemma-test",
        "a" * 64,
        transport=httpx.MockTransport(handler),
    )


@pytest.fixture(params=["fake", "llamacpp"])
def backend(request: pytest.FixtureRequest) -> Iterator[InferenceBackend]:
    if request.param == "fake":
        yield FakeInferenceBackend(canned_text='{"ok": true}')  # no lifecycle — close() not on port
        return
    real = _llamacpp(_ok_handler)
    yield real
    real.close()  # the concrete adapter owns its client; bootstrap closes it likewise (R-ARCH-3)


def test_infer_returns_result_with_provenance(backend: InferenceBackend) -> None:
    result = backend.infer(InferenceRequest(prompt="hello", seed=0))
    assert isinstance(result.text, str)
    assert result.model_id
    assert len(result.model_sha256) == 64  # provenance is stamped on every result (INV-6)
    # A backend not told its hash is verified must never imply one (INV-6): trust stays UNVERIFIED.
    assert result.model_trust is ProvenanceTrust.UNVERIFIED


def test_health_is_boolean(backend: InferenceBackend) -> None:
    assert isinstance(backend.health(), bool)
