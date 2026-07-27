"""The Py↔JS contract has ONE source: the Band/Verdict enums (ADR-0018).

The server injects the enum values into the page and the UI validates its labels against them at
load; these tests are the CI guard that catches a rename/addition in Python the UI forgot to mirror
BEFORE it ships, rather than at runtime in the browser.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from ghirbal.adapters.inbound.http.app import create_app
from ghirbal.adapters.inbound.http.schemas import MAX_BATCH_CVS, TEST_GATE_MIN_CVS
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import (
    InMemoryRubricStore,
    InMemoryScorecardRepository,
)
from ghirbal.application.use_cases.batch_score import Band
from ghirbal.domain.value_objects import RequirementCategory, RubricSource, Verdict

_VOCAB_JS = (
    Path(__file__).resolve().parents[2] / "src/ghirbal/adapters/inbound/http/static/js/vocab.js"
).read_text(encoding="utf-8")


def _served_index() -> str:
    app = create_app(
        TextDocumentParser(),
        FakeInferenceBackend(),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
    )
    return TestClient(app, base_url="http://localhost").get("/").text


def test_page_injects_the_current_enum_vocabulary() -> None:
    html = _served_index()
    assert ",".join(b.value for b in Band) in html  # the JS reads bands from here, not a hardcode
    assert ",".join(v.value for v in Verdict) in html
    assert ",".join(c.value for c in RequirementCategory) in html  # categories, not a JS hardcode
    assert ",".join(s.value for s in RubricSource) in html  # provenance sources, not a JS hardcode
    assert "{{BANDS}}" not in html and "{{VERDICTS}}" not in html  # placeholders were replaced
    assert "{{CATEGORIES}}" not in html and "{{SOURCES}}" not in html


def test_page_injects_the_batch_cap_from_the_server() -> None:
    # The UI refuses an over-cap selection using THIS value, so it must equal the server's cap — a
    # drift would let the browser read/send more than the server accepts (ADR-0018/0019).
    html = _served_index()
    assert f'content="{MAX_BATCH_CVS}"' in html
    assert "{{MAX_BATCH_CVS}}" not in html  # placeholder was replaced


def test_page_injects_the_quick_test_gate_from_the_server() -> None:
    # The wizard offers a quick test above this CV count; single-sourced from the server (ADR-0024)
    # like the batch cap, so the client threshold can't drift.
    html = _served_index()
    assert f'name="ghirbal-test-gate" content="{TEST_GATE_MIN_CVS}"' in html
    assert "{{TEST_GATE}}" not in html  # placeholder was replaced


def test_creator_credit_is_present_in_the_served_page() -> None:
    html = _served_index()
    assert '<meta name="author" content="Ali Odeh"' in html
    footer = html.split('<footer class="foot">', 1)[1].split("</footer>", 1)[0]
    assert "Ali Odeh" in footer


def test_frontend_labels_cover_every_enum_value() -> None:
    # vocab.js must define a label for every Band + Verdict value. A value present in Python but
    # missing from vocab.js fails HERE, in CI — the exact "change one, forget the other" drift.
    for b in Band:
        assert f"{b.value}:" in _VOCAB_JS or f'"{b.value}"' in _VOCAB_JS, (
            f"band '{b.value}' has no label/section in vocab.js"
        )
    for v in Verdict:
        assert f"{v.value}:" in _VOCAB_JS or f'"{v.value}"' in _VOCAB_JS, (
            f"verdict '{v.value}' has no label in vocab.js"
        )
    for c in RequirementCategory:
        assert f'"{c.value}"' in _VOCAB_JS, f"category '{c.value}' has no group in vocab.js"
    for s in RubricSource:
        assert f"{s.value}:" in _VOCAB_JS, f"source '{s.value}' has no badge in vocab.js"
