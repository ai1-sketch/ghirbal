"""The /rubric assemble + approve endpoints — server-side approval (ADR-0016, KILL-1)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from ghirbal.adapters.inbound.http.app import create_app
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import (
    InMemoryRubricStore,
    InMemoryScorecardRepository,
)


def _client(backend: FakeInferenceBackend | None = None) -> TestClient:
    app = create_app(
        TextDocumentParser(),
        backend or FakeInferenceBackend(),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
    )
    return TestClient(
        app,
        base_url="http://localhost",
        headers={"Origin": "http://localhost", "X-CSRF-Token": app.state.csrf_token},
    )


def test_create_rubric_returns_version_and_pending_requirements() -> None:
    resp = _client().post("/rubric", json={"must_have_text": "5 years Python\nUAE driving license"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["approved"] is False  # stored pending — only the human approves (INV-8)
    assert [r["text"] for r in data["requirements"]] == ["5 years Python", "UAE driving license"]
    assert all(r["category"] == "must_have" for r in data["requirements"])
    assert all(r["source"] == "typed" for r in data["requirements"])


def test_approve_flips_the_stored_rubric() -> None:
    client = _client()
    version = client.post("/rubric", json={"must_have_text": "python"}).json()["version"]
    resp = client.post(f"/rubric/{version}/approve")
    assert resp.status_code == 200
    assert resp.json()["approved"] is True


def test_three_inputs_produce_must_have_and_nice_to_have() -> None:
    client = _client()
    resp = client.post(
        "/rubric",
        json={
            "must_have_text": "إتقان Python",
            "nice_to_have_text": "معرفة Docker",
            "jd_context": "نبحث عن مطور ذكاء اصطناعي",
        },
    )
    assert resp.status_code == 200
    cats = {r["text"]: r["category"] for r in resp.json()["requirements"]}
    assert cats == {"إتقان Python": "must_have", "معرفة Docker": "nice_to_have"}
    # Approving that version, then scoring against it, must carry the JD (INV-6): a wrong version
    # that dropped the JD would fail closed on read. Here we just prove approve works end to end.
    version = resp.json()["version"]
    assert client.post(f"/rubric/{version}/approve").json()["approved"] is True


def test_a_nice_to_have_alone_is_a_valid_rubric() -> None:
    # The candidate can be scored with only preferred criteria; nothing gates, but it is not empty.
    resp = _client().post("/rubric", json={"must_have_text": "", "nice_to_have_text": "Docker"})
    assert resp.status_code == 200
    assert resp.json()["requirements"][0]["category"] == "nice_to_have"


def test_empty_must_have_is_422() -> None:
    resp = _client().post("/rubric", json={"must_have_text": "   \n\n  "})
    assert resp.status_code == 422  # EmptyRubric — no requirements from any source


def test_approve_unknown_version_is_404() -> None:
    assert _client().post("/rubric/deadbeef/approve").status_code == 404


def test_prepare_warns_when_the_criteria_are_a_pasted_document() -> None:
    # Wrong-box: a CV pasted into the criteria box. The model classifies it a document (by type, not
    # length); the confirm screen warns. The rubric is still assembled (INV-8 — the human decides).
    backend = FakeInferenceBackend(canned_text="النص سيرة شخص.\nمستند_كامل")
    resp = _client(backend).post("/rubric", json={"must_have_text": "الاسم: خالد. خبرتي..."})
    assert resp.status_code == 200
    assert resp.json()["criteria_look_like_document"] is True


def test_prepare_does_not_warn_on_a_normal_criteria_list() -> None:
    backend = FakeInferenceBackend(canned_text="قائمة معايير.\nمعايير_فرز")
    resp = _client(backend).post("/rubric", json={"must_have_text": "خبرة في Python\nقيادة فريق"})
    assert resp.json()["criteria_look_like_document"] is False


def test_suggest_drafts_criteria_and_stores_nothing() -> None:
    backend = FakeInferenceBackend(canned_text="MUST: إتقان Python\nNICE: معرفة Docker")
    client = _client(backend)
    resp = client.post("/rubric/suggest", json={"jd_text": "نبحث عن مطور ذكاء اصطناعي"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["must_have_text"] == "إتقان Python"
    assert data["nice_to_have_text"] == "معرفة Docker"
    assert data["truncated"] is False
    # A suggestion creates NO rubric — its response has no version to approve (INV-8). The human
    # still goes through /rubric to author one. (The DTO shape itself guarantees this.)
    assert "version" not in data


def test_suggest_refuses_a_cv_in_the_jd_box() -> None:
    # Wrong-box guard (ADR-0022): the classify pass ends with the CV marker, the endpoint surfaces
    # it, and no criteria are fabricated from the pasted CV.
    backend = FakeInferenceBackend(canned_text="يخصّ شخصًا يصف نفسه.\nسيرة_ذاتية")
    resp = _client(backend).post("/rubric/suggest", json={"jd_text": "الاسم: أحمد. خبرتي: ..."})
    assert resp.status_code == 200
    data = resp.json()
    assert data["not_a_job_description"] is True
    assert data["must_have_text"] == "" and data["nice_to_have_text"] == ""


def test_suggest_requires_a_non_empty_jd() -> None:
    assert _client().post("/rubric/suggest", json={"jd_text": ""}).status_code == 422


def test_suggest_needs_origin_and_csrf() -> None:
    # It runs the model, so it is a mutation guarded like every other POST — only the rendered UI
    # (which holds the token) can trigger it.
    app = create_app(
        TextDocumentParser(),
        FakeInferenceBackend(),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
    )
    bare = TestClient(app, base_url="http://localhost")
    assert bare.post("/rubric/suggest", json={"jd_text": "x"}).status_code == 403
