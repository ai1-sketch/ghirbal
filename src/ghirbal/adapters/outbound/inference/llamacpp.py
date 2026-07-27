"""llama.cpp inference backend — an HTTP client for a local llama-server (ADR-0013).

The model runs in a separate local process (llama.cpp's `llama-server`); this
adapter is only the client. It talks to **loopback** — nothing leaves the device
(INV-1). A GBNF grammar (built upstream) constrains the output to valid block ids
and verdict enums; the model never emits a score (INV-2). Every result carries the
model/runtime identity as provenance (INV-6). Any transport or protocol failure
becomes a typed, fail-closed error (INV-4) — never a raw crash.
"""

from __future__ import annotations

import logging
from typing import Any, cast
from urllib.parse import urlparse

import httpx

from ghirbal.application.ports.inference import InferenceRequest, InferenceResult, StopReason
from ghirbal.domain.errors import BackendTimeout, BackendUnavailable, InvalidBackendResponse
from ghirbal.domain.limits import LOOPBACK_HOSTS
from ghirbal.domain.value_objects import ProvenanceTrust

_DEFAULT_TIMEOUT_SECONDS = 120.0
_HTTP_OK = 200

# llama-server's own words for why it stopped, VERIFIED against b10015 (not guessed): a natural stop
# reports stop_type="eos"; hitting a caller-supplied stop string reports stop_type="word" (a CLEAN
# end — generation stopped exactly where we asked, e.g. the notes fence); hitting the token ceiling
# reports stop_type="limit" with the text cut mid-sentence. `truncated` is a DIFFERENT fact — the
# PROMPT did not fit, so the model never saw all its input — which is equally unusable, so both map
# to TRUNCATED.
_STOP_TYPES: dict[str, StopReason] = {
    "eos": StopReason.COMPLETE,
    "word": StopReason.COMPLETE,
    "limit": StopReason.TRUNCATED,
}

logger = logging.getLogger(__name__)


class LlamaCppBackend:
    def __init__(  # noqa: PLR0913 — provenance identity (url/id/sha/trust) + injectable transport/timeout
        self,
        base_url: str,
        model_id: str,
        model_sha256: str,
        *,
        trust: ProvenanceTrust = ProvenanceTrust.UNVERIFIED,
        model_quantization: str = "unknown",
        llama_cpp_build: str = "unknown",
        transport: httpx.BaseTransport | None = None,  # a test MockTransport; the client is ours
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        api_key: str = "",
    ) -> None:
        self._base_url = base_url.rstrip("/")
        # INV-1 made STRUCTURAL: reject a non-loopback base_url so a DIRECT caller (bypassing the
        # Settings validator) can't send the CV-prompt POST off the device (red-team). Composition
        # validates the URL; this covers a direct caller.
        if urlparse(self._base_url).hostname not in LOOPBACK_HOSTS:
            raise ValueError(f"inference base_url must be loopback (INV-1); got {base_url!r}")
        self._model_id = model_id
        self._model_sha256 = model_sha256
        # How far to trust that hash (decided by the composition root, which knows whether the app
        # hashed the served bytes itself). Defaults to the least-trusting state (INV-6).
        self._trust = trust
        # Configuration facts are injected once by bootstrap, like model id/hash. They never need
        # a per-inference properties round trip, and an uninformed caller records only unknown.
        self._model_quantization = model_quantization
        self._llama_cpp_build = llama_cpp_build
        # trust_env=False is load-bearing for INV-1, not a default: httpx otherwise reads
        # HTTP(S)_PROXY from the environment and would route this loopback POST — the whole CV
        # prompt — through a corporate/system proxy, off the device. The client is ALWAYS built here
        # (a test injects only a transport, never a whole Client) so INV-1 is STRUCTURAL, not a
        # comment on a caller: there is no path that yields a proxy-reading client.
        # The managed llama-server is launched with `--api-key` (bootstrap/model_server.py) because
        # WITHOUT one its /completion answers any cross-origin browser tab and one request can hold
        # the single --parallel 1 slot for a whole screening run (red-team, MEASURED). Sent as a
        # default header so every request carries it; empty on the bring-your-own-server path, where
        # there is no credential to send. /health is exempt server-side, so health() is unaffected.
        self._client = httpx.Client(
            base_url=self._base_url,
            timeout=timeout,
            trust_env=False,
            transport=transport,
            headers={"Authorization": f"Bearer {api_key}"} if api_key else None,
        )

    def infer(self, request: InferenceRequest) -> InferenceResult:
        payload: dict[str, Any] = {
            "prompt": request.prompt,
            "n_predict": request.max_tokens,
            "temperature": 0.0,  # greedy decoding for determinism (INV-6)
            "seed": request.seed,
            # Prefix-KV reuse across requests. On for scoring (default), OFF for the wrong-box
            # classifiers (see InferenceRequest.cache_prompt) so a borderline verdict can't flip on
            # reused-vs-fresh state — reproducible for the same input (INV-6).
            "cache_prompt": request.cache_prompt,
        }
        if request.grammar is not None:
            payload["grammar"] = request.grammar
        if request.stop:
            payload["stop"] = list(request.stop)
        data = self._post_completion(payload)
        return InferenceResult(
            text=_content(data),
            model_id=self._model_id,
            model_sha256=self._model_sha256,
            model_trust=self._trust,
            stop_reason=_stop_reason(data),
            model_quantization=self._model_quantization,
            llama_cpp_build=self._llama_cpp_build,
        )

    def close(self) -> None:
        # We built the client in __init__ (a test injects only a transport, never a Client), so we
        # own its lifecycle. On the CONCRETE adapter only — the port carries no lifecycle, so the
        # fakes stay plain; bootstrap, which knows the concretes, calls this (R-ARCH-3).
        # KNOWN EDGE (red-team): infer()/health() AFTER close() raises httpx's raw RuntimeError,
        # outside this module's typed-error contract. The HTTP path cannot reach it (bootstrap
        # orders close() after uvicorn stops serving), but an in-flight batch runs on daemon threads
        # shutdown does NOT quiesce (batch_runner): such a thread's next infer() DOES hit the closed
        # client. Contained downstream, not here — _score_one's per-CV catch turns it into a
        # fail-closed review row on a job no one will read (INV-4); narrowing that catch would need
        # stopping the batch loop before the adapters close.
        self._client.close()

    def health(self) -> bool:
        try:
            return self._client.get("/health").status_code == _HTTP_OK
        except httpx.HTTPError:
            logger.warning("event=backend_health_false base_url=%s", self._base_url)  # loopback
            return False

    def _post_completion(self, payload: dict[str, Any]) -> dict[str, Any]:
        # Only transport-level, content-free fields (base_url is loopback, INV-1) — never the
        # prompt, grammar, or response body (R-PII-1). Failures fail closed upstream (INV-4).
        try:
            response = self._client.post("/completion", json=payload)
        except httpx.TimeoutException as exc:
            logger.warning("event=backend_timeout base_url=%s", self._base_url)
            raise BackendTimeout(str(exc)) from exc
        except httpx.HTTPError as exc:
            logger.warning(
                "event=backend_unavailable base_url=%s exc_type=%s",
                self._base_url,
                type(exc).__name__,
            )
            raise BackendUnavailable(str(exc)) from exc
        if response.status_code != _HTTP_OK:
            logger.warning("event=invalid_backend_response status_code=%s", response.status_code)
            raise InvalidBackendResponse(f"llama-server returned status {response.status_code}")
        try:
            data = response.json()
        except ValueError as exc:
            logger.warning("event=invalid_backend_response reason=%s", "body_not_json")
            raise InvalidBackendResponse("response body was not JSON") from exc
        if not isinstance(data, dict):
            logger.warning("event=invalid_backend_response reason=%s", "body_not_object")
            raise InvalidBackendResponse("response body was not a JSON object")
        return cast(dict[str, Any], data)


def _content(data: dict[str, Any]) -> str:
    content = data.get("content")
    if not isinstance(content, str):
        # Absent or non-text -> the response is unusable; fail closed upstream (INV-4).
        logger.warning("event=invalid_backend_response reason=%s", "no_content_field")
        raise InvalidBackendResponse("response had no text 'content' field")
    return content


def _stop_reason(data: dict[str, Any]) -> StopReason:
    """Map llama-server's stop fields to the port's vocabulary — fail closed on anything unfamiliar.

    A prompt that did not fit (`truncated`) is as unusable as an output that was cut
    (`stop_type="limit"`): in both cases the text is not a whole answer to the whole question.
    An unrecognised or absent `stop_type` is UNKNOWN, never COMPLETE — we never claim wholeness we
    cannot see (INV-4).
    """
    if data.get("truncated") is True:
        return StopReason.TRUNCATED
    stop_type = data.get("stop_type")
    if not isinstance(stop_type, str):
        return StopReason.UNKNOWN
    return _STOP_TYPES.get(stop_type, StopReason.UNKNOWN)
