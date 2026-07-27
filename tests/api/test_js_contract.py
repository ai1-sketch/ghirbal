"""The Py↔JS HTTP contract, pinned in CI (SSOT audit, phase 3).

Route paths (and the HTTP method each call site uses), batch job-status values, and request/response
DTO field names are inherently duplicated across the HTTP boundary: Python defines them, the
no-build browser JS reads them by literal. There is no shared source to import, so these tests are
the guard — a Python rename that the JS didn't follow (or vice-versa) fails HERE, not silently in
the browser. They read the real JS source files.
"""

from __future__ import annotations

import re
from pathlib import Path

import pydantic

from ghirbal.adapters.inbound.http import schemas
from ghirbal.adapters.inbound.http.app import create_app
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import (
    InMemoryRubricStore,
    InMemoryScorecardRepository,
)
from ghirbal.application.use_cases.batch_runner import JobFailure, JobStatus
from ghirbal.application.use_cases.batch_score import BatchItemError

_JS_DIR = Path(__file__).resolve().parents[2] / "src/ghirbal/adapters/inbound/http/static/js"
_JS_SOURCE = "\n".join(p.read_text(encoding="utf-8") for p in _JS_DIR.glob("*.js"))


def _app() -> object:
    return create_app(
        TextDocumentParser(),
        FakeInferenceBackend(),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
    )


def test_js_calls_only_real_server_routes() -> None:
    # Every path the JS fetch()/postJson()s must be the start of a real server route — so a route
    # rename (or a JS typo) is caught, not left to 404 in the browser.
    app = _app()
    real = {getattr(r, "path", "") for r in app.routes}  # type: ignore[attr-defined]
    # Every "/..."-looking string literal in the JS (the pieces it concatenates into request URLs —
    # "/batch", "/batch/", "/rubric/", "/approve", "/scorecard/") must be a SUBSTRING of some real
    # route. Substring (not just prefix) so a renamed SUFFIX like /approve is caught too, not only a
    # renamed base — the whole compound path is pinned, not just its head.
    js_paths = set(re.findall(r'"(/[a-zA-Z0-9_/-]*)"', _JS_SOURCE))
    assert js_paths, "no JS route literals found — the regex or the JS moved"
    for path in js_paths:
        assert any(path in route for route in real), (
            f"JS uses path piece '{path}', absent from every server route"
        )


# api.js is the ONE fetch site: postJson sends method "POST"; getJson passes no method option, so
# fetch defaults to GET. A new helper (a DELETE, say) must be added here to be pinned.
_METHOD_BY_HELPER = {"getJson": "GET", "postJson": "POST"}


def test_js_calls_use_the_method_the_server_route_serves() -> None:
    # The path test above cannot see a fetch switched from POST to GET (or vice-versa) — that
    # passed CI and 405/422'd at runtime. Pin the METHOD per call site too. The character after the
    # path literal tells its role: `,`/`)` -> the literal IS the whole path (exact route match
    # required); `+` -> a concatenated prefix of a parameterized route ("/rubric/" + v +
    # "/approve"), the same prefix tolerance the path test grants those pieces.
    app = _app()
    real = {
        (method, getattr(route, "path", ""))
        for route in app.routes  # type: ignore[attr-defined]
        for method in getattr(route, "methods", None) or ()
    }
    calls = re.findall(r'\b(getJson|postJson)\(\s*"(/[^"]*)"\s*([,)+])', _JS_SOURCE)
    assert calls, "no JS call sites found — the helpers or the regex moved"
    for helper, path, next_char in calls:
        method = _METHOD_BY_HELPER[helper]
        if next_char == "+":
            ok = any(m == method and r.startswith(path) for m, r in real)
        else:
            ok = (method, path) in real
        assert ok, f"JS calls {method} '{path}', which no server route serves with that method"


def test_js_job_status_values_are_defined_by_the_enum() -> None:
    # The poller branches on literal status strings; each must be a JobStatus value (one source).
    js_statuses = set(re.findall(r'status\s*[!=]==\s*"([a-z_]+)"', _JS_SOURCE))
    assert js_statuses, "no JS status comparisons found — the poller or the regex moved"
    known = {s.value for s in JobStatus}
    assert js_statuses <= known, f"JS status(es) {js_statuses - known} not in JobStatus {known}"


def test_js_batch_failure_values_are_defined_by_the_enum() -> None:
    # terminal.js branches on `st.failure === "model_unavailable"` to show the model-down banner
    # (F036); every such literal must be a JobFailure value, so a server rename fails HERE.
    js_failures = set(re.findall(r'failure\s*[!=]==\s*"([a-z_]+)"', _JS_SOURCE))
    assert js_failures, "no JS failure comparisons found — terminal.js or the regex moved"
    known = {f.value for f in JobFailure}
    assert js_failures <= known, f"JS failure(s) {js_failures - known} not in JobFailure {known}"


def test_js_error_category_labels_cover_exactly_the_server_enum() -> None:
    # vocab.ERROR_AR localises each BatchItem.error category token (results.js/export.js do
    # ERROR_AR[item.error]). Its keys must be EXACTLY the server BatchItemError values — a new
    # server category would otherwise render forever as the "other" fallback, and a JS key is dead.
    vocab = (_JS_DIR / "vocab.js").read_text(encoding="utf-8")
    block = re.search(r"export const ERROR_AR\s*=\s*\{(.*?)\}", vocab, re.DOTALL)
    assert block, "ERROR_AR object not found in vocab.js"
    error_keys = set(re.findall(r"(\w+)\s*:", block.group(1)))
    server_tokens = {e.value for e in BatchItemError}
    assert error_keys == server_tokens, (
        f"ERROR_AR keys {error_keys} != server BatchItemError {server_tokens} (category drift)"
    )


# Response-DTO fields the browser deliberately does NOT read (server-only). Anything here is an
# explicit, reviewed exception; everything else MUST appear in the JS, so a field rename breaks CI.
_JS_IGNORES = {
    "coverage",
    "provenance",
    "assessed",
    "unassessable",
    "model_id",
    "model_sha256",
    "model_trust",
    # Server-only like the rest of provenance: it is stamped for the durable record + audit
    # (INV-6), not rendered. The UI's honest signal is needs_review, which grounding already
    # feeds (ADR-0027) — surfacing "active" beside a verdict would invite reading it as a
    # per-claim guarantee, which is exactly what the enum's docstring forbids.
    "grounding",
    "rubric_version",
    "prompt_version",
    "schema_version",
    # Server-only like the rest of provenance: the INV-6 audit record's inference/extraction/input
    # identity, stamped for durable comparability, not rendered in the UI (GHIRBAL-001).
    "model_quantization",
    "llama_cpp_build",
    "extractor",
    "input_hash",
    "approved",
    # NOTE: `failure` used to live here (server-only) but terminal.js now READS it to show the
    # model-down banner (F036), so it is verified by the response-field test like any read field,
    # and its VALUES are pinned by test_js_batch_failure_values_are_defined_by_the_enum.
}

_RESPONSE_DTOS = [
    schemas.BatchStatusOut,
    schemas.BatchItemOut,
    schemas.BandSummaryOut,
    schemas.BatchStartOut,
    schemas.ScorecardOut,
    schemas.CoverageOut,
    schemas.ScoredRequirementOut,
    schemas.ProvenanceOut,
    schemas.RubricOut,
    schemas.RequirementOut,
    schemas.SuggestedCriteriaOut,
]


def test_js_reads_every_response_field_or_it_is_an_explicit_exception() -> None:
    # For each field of each response DTO: either the JS references it by name, or it is on the
    # server-only allowlist above. A server-side rename makes the NEW name absent from both -> fail.
    missing: list[str] = []
    for dto in _RESPONSE_DTOS:
        assert issubclass(dto, pydantic.BaseModel)
        for field in dto.model_fields:
            # Require a DOT read (item.band). A bare "band" would false-pass on a CSS class
            # ("band-count") or tag name and miss a rename; the JS reads every field via dot.
            in_js = re.search(rf"\.{re.escape(field)}\b", _JS_SOURCE) is not None
            if not in_js and field not in _JS_IGNORES:
                missing.append(f"{dto.__name__}.{field}")
    assert not missing, (
        "response field(s) neither read by the JS nor on the server-only allowlist "
        f"(rename drift?): {missing}"
    )


# Request fields the JS deliberately never sends — the server default (or the server-side decode)
# applies. Anything here is an explicit, reviewed exception; everything else MUST appear in the JS
# as an object-literal key, so a request-key typo/rename breaks CI instead of 422-ing at runtime.
_JS_REQUEST_IGNORES = {
    # The JS uploads every CV as raw bytes (content_b64) — never text — so the SERVER is the single
    # decoder (ADR-0026); `content` exists for text-capable clients and the Python tests.
    "content",
}

_REQUEST_DTOS = [
    schemas.AnalyzeRequest,
    schemas.BatchRequest,
    schemas.BatchCvIn,
    schemas.CreateRubricRequest,
    schemas.SuggestRequirementsRequest,
]


def test_js_sends_every_request_field_or_it_is_an_explicit_exception() -> None:
    # Mirror of the response test for the REQUEST direction: for each field of each request DTO,
    # either the JS builds it as a payload key, or it is on the allowlist above. A server-side
    # rename makes the NEW name absent from both -> fail (previously a silent runtime 422).
    missing: list[str] = []
    for dto in _REQUEST_DTOS:
        assert issubclass(dto, pydantic.BaseModel)
        for field in dto.model_fields:
            # Require a KEY position (`field:` or `"field":`). The lookbehind rejects a property
            # read before a ternary colon (`el.content ? el.content : ""` must not count as the JS
            # sending `content`) — the request-side twin of the response test's dot-read precision.
            escaped = re.escape(field)
            in_js = re.search(rf'(?:"{escaped}"|(?<!\.)\b{escaped})\s*:', _JS_SOURCE) is not None
            if not in_js and field not in _JS_REQUEST_IGNORES:
                missing.append(f"{dto.__name__}.{field}")
    assert not missing, (
        f"request field(s) neither sent by the JS nor on the allowlist (rename drift?): {missing}"
    )
