"""The /rubric assemble + approve endpoints — server-side approval (ADR-0016, KILL-1)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from ghirbal.adapters.inbound.http.app import create_app
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import (
    InMemoryRubricStore,
    InMemoryScorecardRepository,
)
from ghirbal.application.use_cases import assemble_rubric_submission as assemble_module
from ghirbal.domain.limits import MAX_REQUIREMENTS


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


def test_over_limit_rubric_is_413_before_the_wrong_box_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _unexpected(*_args: object, **_kwargs: object) -> bool:
        raise AssertionError("over-limit rubric reached the model")

    monkeypatch.setattr(assemble_module, "criteria_look_like_document", _unexpected)
    must_have = "\n".join(f"requirement {index}" for index in range(MAX_REQUIREMENTS))
    resp = _client().post(
        "/rubric", json={"must_have_text": must_have, "nice_to_have_text": "one too many"}
    )
    assert resp.status_code == 413


def test_http_rubric_allows_exactly_the_requirement_budget() -> None:
    criteria = "\n".join(f"requirement {index}" for index in range(MAX_REQUIREMENTS))
    resp = _client().post("/rubric", json={"must_have_text": criteria, "force_criteria": True})
    assert resp.status_code == 200
    assert len(resp.json()["requirements"]) == MAX_REQUIREMENTS


def test_kept_suggested_lines_are_badged_jd_extracted_at_the_gate() -> None:
    # End-to-end provenance (ADR-0015): the wizard forwards its suggestion snapshot, so a line the
    # model drafted and the human KEPT verbatim reaches the approval gate tagged jd_extracted, while
    # an edited or typed line reads as typed — the recruiter sees which text is machine-made.
    resp = _client().post(
        "/rubric",
        json={
            "must_have_text": "5 years Python\nhand-typed extra",
            "suggested_must_have": "5 years Python\n5 years Java",
        },
    )
    assert resp.status_code == 200
    by_text = {r["text"]: r["source"] for r in resp.json()["requirements"]}
    assert by_text == {"5 years Python": "jd_extracted", "hand-typed extra": "typed"}


def test_a_suggested_line_promoted_to_must_across_boxes_stays_jd_extracted() -> None:
    # The model drafted "Docker" as nice-to-have; the human moved it to must-have verbatim. Its TEXT
    # is still machine-authored, so it stays jd_extracted (matched against the union of both boxes).
    resp = _client().post(
        "/rubric",
        json={"must_have_text": "Docker", "suggested_nice_to_have": "Docker"},
    )
    assert resp.status_code == 200
    assert resp.json()["requirements"][0]["source"] == "jd_extracted"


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


def test_prepare_warns_and_assembles_nothing_when_the_criteria_are_a_document() -> None:
    # Wrong-box: a CV pasted into the criteria box. The model classifies it a document (by type, not
    # length), so the server assembles and stores NOTHING — no garbage criteria, and no version to
    # approve. Symmetric with /suggest refusing a CV in the JD box (ADR-0022).
    backend = FakeInferenceBackend(canned_text="النص سيرة شخص.\nخيار_ب")
    resp = _client(backend).post("/rubric", json={"must_have_text": "الاسم: خالد. خبرتي..."})
    assert resp.status_code == 200
    data = resp.json()
    assert data["criteria_look_like_document"] is True
    assert data["requirements"] == []  # NOT assembled from the pasted document
    assert data["version"] == ""  # no rubric created — nothing to approve


def test_prepare_does_not_warn_on_a_normal_criteria_list() -> None:
    backend = FakeInferenceBackend(canned_text="قائمة معايير.\nخيار_أ")
    resp = _client(backend).post("/rubric", json={"must_have_text": "خبرة في Python\nقيادة فريق"})
    data = resp.json()
    assert data["criteria_look_like_document"] is False
    assert [r["text"] for r in data["requirements"]] == ["خبرة في Python", "قيادة فريق"]


def test_force_criteria_assembles_even_when_it_looks_like_a_document() -> None:
    # The human overrides the wrong-box warning: force_criteria tells the server to skip the
    # document check and assemble from their text — authorship stays theirs (INV-8), so a real list
    # is never permanently blocked by a misread. The canned "document" verdict is not consulted.
    backend = FakeInferenceBackend(canned_text="النص سيرة.\nخيار_ب")
    resp = _client(backend).post(
        "/rubric",
        json={"must_have_text": "خبرة في Python\nقيادة فريق", "force_criteria": True},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["criteria_look_like_document"] is False
    assert [r["text"] for r in data["requirements"]] == ["خبرة في Python", "قيادة فريق"]


def test_criteria_suggested_skips_the_wrong_box_classify() -> None:
    # The wizard's HONEST origin field (ADR-0024): our own unedited suggestion is correct by
    # construction, so the wrong-box classify is skipped and we assemble even though the canned
    # verdict would flag a document. Distinct from force_criteria (a human override of a warning).
    backend = FakeInferenceBackend(canned_text="النص سيرة.\nخيار_ب")
    resp = _client(backend).post(
        "/rubric",
        json={"must_have_text": "خبرة في Python\nقيادة فريق", "criteria_suggested": True},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["criteria_look_like_document"] is False
    assert [r["text"] for r in data["requirements"]] == ["خبرة في Python", "قيادة فريق"]


def test_reassembling_an_approved_version_reports_it_approved() -> None:
    # create_rubric returned its local (pending) object, so re-submitting criteria that hash to an
    # already-approved version reported approved:false though the store had it approved (Sonnet S1).
    client = _client()
    body = {"must_have_text": "5 years Python", "force_criteria": True}
    version = client.post("/rubric", json=body).json()["version"]
    assert client.post(f"/rubric/{version}/approve").json()["approved"] is True
    again = client.post("/rubric", json=body).json()
    assert again["version"] == version
    assert again["approved"] is True  # the STORE's truth, not a stale local False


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
    backend = FakeInferenceBackend(canned_text="يخصّ شخصًا يصف نفسه.\nخيار_ب")
    resp = _client(backend).post("/rubric/suggest", json={"jd_text": "الاسم: أحمد. خبرتي: ..."})
    assert resp.status_code == 200
    data = resp.json()
    assert data["not_a_job_description"] is True
    assert data["must_have_text"] == "" and data["nice_to_have_text"] == ""


def test_suggest_requires_a_non_empty_jd() -> None:
    assert _client().post("/rubric/suggest", json={"jd_text": ""}).status_code == 422


def test_suggest_rejects_a_whitespace_only_jd() -> None:
    # min_length=1 alone let " \n\t " through with a misleading not_a_job_description:false, then
    # /rubric 422'd the same input (Codex GH-QA-001). A blank JD is now a clean 422 at the boundary.
    assert _client().post("/rubric/suggest", json={"jd_text": "  \n\t  "}).status_code == 422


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
