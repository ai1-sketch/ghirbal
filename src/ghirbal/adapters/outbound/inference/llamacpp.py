"""llama.cpp inference backend — an HTTP client for a local llama-server (ADR-0013).

The model runs in a separate local process (llama.cpp's `llama-server`); this
adapter is only the client. It talks to **loopback** — nothing leaves the device
(INV-1). A GBNF grammar (built upstream) constrains the output to valid block ids
and verdict enums; the model never emits a score (INV-2). Every result carries the
model's id + sha256 as provenance (INV-6). Any transport or protocol failure
becomes a typed, fail-closed error (INV-4) — never a raw crash.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from ghirbal.application.ports.inference import InferenceRequest, InferenceResult
from ghirbal.domain.errors import BackendTimeout, BackendUnavailable, InvalidBackendResponse
from ghirbal.domain.value_objects import ProvenanceTrust

_DEFAULT_TIMEOUT_SECONDS = 120.0
_HTTP_OK = 200

logger = logging.getLogger(__name__)


class LlamaCppBackend:
    def __init__(  # noqa: PLR0913 — provenance identity (url/id/sha/trust) + injectable client/timeout
        self,
        base_url: str,
        model_id: str,
        model_sha256: str,
        *,
        trust: ProvenanceTrust = ProvenanceTrust.UNVERIFIED,
        client: httpx.Client | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model_id = model_id
        self._model_sha256 = model_sha256
        # How far to trust that hash (decided by the composition root, which knows whether the app
        # hashed the served bytes itself). Defaults to the least-trusting state (INV-6).
        self._trust = trust
        self._client = client or httpx.Client(base_url=self._base_url, timeout=timeout)

    def infer(self, request: InferenceRequest) -> InferenceResult:
        payload: dict[str, Any] = {
            "prompt": request.prompt,
            "n_predict": request.max_tokens,
            "temperature": 0.0,  # greedy decoding for determinism (INV-6)
            "seed": request.seed,
            "cache_prompt": True,
        }
        if request.grammar is not None:
            payload["grammar"] = request.grammar
        content = self._post_completion(payload)
        return InferenceResult(
            text=content,
            model_id=self._model_id,
            model_sha256=self._model_sha256,
            model_trust=self._trust,
        )

    def health(self) -> bool:
        try:
            return self._client.get("/health").status_code == _HTTP_OK
        except httpx.HTTPError:
            logger.warning("event=backend_health_false base_url=%s", self._base_url)  # loopback
            return False

    def _post_completion(self, payload: dict[str, Any]) -> str:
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
            content = response.json()["content"]
        except (KeyError, ValueError) as exc:
            logger.warning("event=invalid_backend_response reason=%s", "no_content_field")
            raise InvalidBackendResponse("response had no 'content' field") from exc
        if not isinstance(content, str):
            logger.warning("event=invalid_backend_response reason=%s", "content_not_text")
            raise InvalidBackendResponse("response 'content' was not text")
        return content
