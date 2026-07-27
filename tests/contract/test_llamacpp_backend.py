"""The llama.cpp backend: request shape, response parse, and fail-closed errors (ADR-0013).

All exercised against a mocked HTTP transport — no network, no model (INV-1 holds).
"""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from ghirbal.adapters.outbound.inference.llamacpp import LlamaCppBackend
from ghirbal.application.ports.inference import InferenceRequest, StopReason
from ghirbal.domain.errors import (
    BackendTimeout,
    BackendUnavailable,
    InvalidBackendResponse,
)
from ghirbal.domain.value_objects import ProvenanceTrust

_Handler = Callable[[httpx.Request], httpx.Response]


def _backend(
    handler: _Handler, *, trust: ProvenanceTrust = ProvenanceTrust.UNVERIFIED
) -> LlamaCppBackend:
    # Inject only a MockTransport — the backend always builds its own trust_env=False client, so
    # INV-1 is structural and a test can't accidentally supply a proxy-reading client.
    return LlamaCppBackend(
        "http://127.0.0.1:9999",
        "gemma-test",
        "a" * 64,
        trust=trust,
        model_quantization="QAT-Q4-test",
        llama_cpp_build="b10015-test",
        transport=httpx.MockTransport(handler),
    )


def test_non_loopback_base_url_is_rejected() -> None:
    # INV-1 made structural: a direct caller (bypassing the Settings validator) cannot point the
    # CV-prompt POST off the device — the adapter refuses a non-loopback base_url at construction.
    for url in ("https://outside.example", "http://192.168.1.5:8080"):
        with pytest.raises(ValueError, match="loopback"):
            LlamaCppBackend(url, "m", "0" * 64)


def test_infer_returns_content_and_provenance() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"content": '{"requirements": []}'})

    # The composition root decides the trust; the backend stamps exactly what it was given (INV-6).
    result = _backend(handler, trust=ProvenanceTrust.VERIFIED).infer(InferenceRequest(prompt="p"))
    assert result.text == '{"requirements": []}'
    assert result.model_id == "gemma-test"
    assert result.model_sha256 == "a" * 64
    assert result.model_trust is ProvenanceTrust.VERIFIED
    assert result.model_quantization == "QAT-Q4-test"
    assert result.llama_cpp_build == "b10015-test"


def test_unstated_runtime_provenance_defaults_to_unknown() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"content": "{}", "stop_type": "eos"})

    backend = LlamaCppBackend(
        "http://127.0.0.1:9999",
        "gemma-test",
        "a" * 64,
        transport=httpx.MockTransport(handler),
    )
    result = backend.infer(InferenceRequest(prompt="p"))
    assert result.model_quantization == "unknown"
    assert result.llama_cpp_build == "unknown"


# The field names + values below are VERIFIED against a live llama-server (b10015), not guessed: a
# natural stop reports stop_type="eos"; a caller-supplied stop string reports stop_type="word" (a
# clean end, where we asked); hitting the ceiling reports stop_type="limit" with the text cut
# mid-sentence; and `truncated` is a DIFFERENT fact — the PROMPT did not fit.
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"content": "x", "stop_type": "eos"}, StopReason.COMPLETE),
        ({"content": "x", "stop_type": "word"}, StopReason.COMPLETE),  # stopped where we asked
        ({"content": "x", "stop_type": "limit"}, StopReason.TRUNCATED),
        ({"content": "x", "stop_type": "word", "truncated": True}, StopReason.TRUNCATED),
        ({"content": "x", "stop_type": "odd"}, StopReason.UNKNOWN),  # unfamiliar -> fail closed
        ({"content": "x"}, StopReason.UNKNOWN),  # silent server -> never "complete"
    ],
)
def test_stop_reason_is_read_from_the_server(body: dict[str, object], expected: StopReason) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    assert _backend(handler).infer(InferenceRequest(prompt="p")).stop_reason is expected


def test_missing_content_is_invalid_even_with_a_clean_stop() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"stop_type": "eos"})

    with pytest.raises(InvalidBackendResponse):
        _backend(handler).infer(InferenceRequest(prompt="p"))


def test_grammar_and_greedy_decoding_are_sent() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(200, json={"content": "{}"})

    _backend(handler).infer(InferenceRequest(prompt="p", grammar='root ::= "x"'))
    assert captured["grammar"] == 'root ::= "x"'
    assert captured["temperature"] == 0.0  # determinism (INV-6)


def test_stop_sequences_are_forwarded() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(200, json={"content": "notes", "stop_type": "word"})

    result = _backend(handler).infer(InferenceRequest(prompt="p", stop=("<<<", "END")))
    assert captured["stop"] == ["<<<", "END"]  # the reasoning pass stops at the notes fence
    assert result.stop_reason is StopReason.COMPLETE  # stopping there is a clean end, not a cut


def test_cache_prompt_defaults_on_and_is_forwarded_off() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(200, json={"content": "{}"})

    # Default: on (scoring path keeps prefix reuse).
    _backend(handler).infer(InferenceRequest(prompt="p"))
    assert captured["cache_prompt"] is True
    # The classifiers turn it off so a borderline verdict can't flip on reused state (INV-6).
    _backend(handler).infer(InferenceRequest(prompt="p", cache_prompt=False))
    assert captured["cache_prompt"] is False


def test_non_200_is_invalid_response() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    with pytest.raises(InvalidBackendResponse):
        _backend(handler).infer(InferenceRequest(prompt="p"))


def test_missing_content_is_invalid_response() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"unexpected": 1})

    with pytest.raises(InvalidBackendResponse):
        _backend(handler).infer(InferenceRequest(prompt="p"))


def test_connection_error_is_unavailable() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(BackendUnavailable):
        _backend(handler).infer(InferenceRequest(prompt="p"))


def test_timeout_is_backend_timeout() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(BackendTimeout):
        _backend(handler).infer(InferenceRequest(prompt="p"))


def test_health_reflects_server_status() -> None:
    def up(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200 if request.url.path == "/health" else 404)

    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    assert _backend(up).health() is True
    assert _backend(down).health() is False


def test_default_client_ignores_an_ambient_proxy_so_the_prompt_stays_on_box(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # INV-1. httpx reads HTTP(S)_PROXY from the environment by default (trust_env), so the DEFAULT
    # client — the one real deployments use — would send this loopback POST, i.e. the whole CV
    # prompt, to a corporate/system proxy off the device. trust_env=False must keep it direct.
    #
    # No injected client here: the fix lives in the default construction path, so the test must
    # exercise it. The autouse block_network guard is the oracle — a connect to the NON-loopback
    # proxy raises its RuntimeError (this test would then error); a direct loopback connect is
    # simply refused, which health() catches and reports as False.
    monkeypatch.setenv("HTTP_PROXY", "http://192.0.2.1:9999")
    monkeypatch.setenv("HTTPS_PROXY", "http://192.0.2.1:9999")
    backend = LlamaCppBackend("http://127.0.0.1:9", "gemma-test", "a" * 64)
    assert backend.health() is False


def test_ctor_timeout_is_applied_to_the_client() -> None:
    # F068: composition passes settings.inference_timeout_seconds into this ctor; the value must
    # reach the httpx client's read timeout (the seam that bounds one inference round trip). Built
    # with a MockTransport so no network call is made — the client is inspected, never used.
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"content": "{}"})

    backend = LlamaCppBackend(
        "http://127.0.0.1:9999",
        "gemma-test",
        "a" * 64,
        transport=httpx.MockTransport(handler),
        timeout=5.0,
    )
    assert backend._client.timeout.read == 5.0  # noqa: SLF001 — white-box: pins the wiring seam


def test_the_client_is_always_ours_and_trust_env_false_even_with_an_injected_transport() -> None:
    # INV-1 is now STRUCTURAL: the backend builds its own client, so an injected transport (tests)
    # can never smuggle in a trust_env=True (proxy-reading) client. A caller CANNOT pass a whole
    # Client — the parameter is gone — so the offline promise no longer rests on a comment.
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"content": "{}"})

    backend = _backend(handler)
    assert backend._client.trust_env is False  # noqa: SLF001


def test_default_client_never_proxies_the_cv_prompt_on_infer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The health test above proves the /health GET goes direct; this asserts the same on the path
    # that actually carries CV text — POST /completion via infer(). They share one client today, so
    # this also guards against a future refactor giving infer() its own (proxy-honoring) client.
    monkeypatch.setenv("HTTP_PROXY", "http://192.0.2.1:9999")
    monkeypatch.setenv("HTTPS_PROXY", "http://192.0.2.1:9999")
    backend = LlamaCppBackend("http://127.0.0.1:9", "gemma-test", "a" * 64)
    # Direct loopback refused -> BackendUnavailable. If it dialed the proxy, block_network's
    # RuntimeError would propagate (not a GhirbalError) and fail this test instead.
    with pytest.raises(BackendUnavailable):
        backend.infer(InferenceRequest(prompt="confidential CV text"))
