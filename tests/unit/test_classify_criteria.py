"""The model tells a criteria list from a pasted document by TYPE, not length (ADR-0022).

A length rule can't: a long single criterion is legit, several criteria share a line, and a document
pasted with newlines is all-short-lines. The model reasons then ends with an underscore marker; only
that marker (never the reasoning prose) flags a document. Warning only — never blocks (INV-8).
"""

from __future__ import annotations

from ghirbal.application.ports.inference import InferenceRequest, InferenceResult, StopReason
from ghirbal.application.use_cases.classify_criteria import criteria_look_like_document
from ghirbal.domain.errors import BackendUnavailable


class _Backend:
    def __init__(self, text: str) -> None:
        self._text = text
        self.request: InferenceRequest | None = None

    def infer(self, request: InferenceRequest) -> InferenceResult:
        self.request = request
        return InferenceResult(self._text, "fake", "0" * 64, stop_reason=StopReason.COMPLETE)

    def health(self) -> bool:
        return True


class _DeadBackend:
    def infer(self, request: InferenceRequest) -> InferenceResult:
        raise BackendUnavailable("model down")

    def health(self) -> bool:
        return False


def test_a_criteria_list_is_not_flagged() -> None:
    b = _Backend("قائمة متطلّبات قصيرة.\nمعايير_فرز")
    assert criteria_look_like_document("خبرة في Python\nقيادة فريق", "", b) is False


def test_a_pasted_document_is_flagged() -> None:
    b = _Backend("النص سيرة شخص يصف نفسه.\nمستند_كامل")
    assert criteria_look_like_document("الاسم: خالد. خبرتي 10 سنوات...", "", b) is True


def test_the_marker_only_fires_on_the_underscore_verdict() -> None:
    # The reasoning prose may say "مستند" (space) while weighing; only the underscore token flags.
    b = _Backend("قد يبدو مستندًا لكنه في الحقيقة معايير.\nمعايير_فرز")
    assert criteria_look_like_document("خبرة في Python", "", b) is False


def test_empty_criteria_never_calls_the_model() -> None:
    b = _Backend("مستند_كامل")  # would flag — but must not even be called
    assert criteria_look_like_document("   ", "  ", b) is False
    assert b.request is None


def test_a_model_failure_fails_open() -> None:
    # The guard is an assist; on model failure, proceed — the human reviews the criteria anyway.
    assert criteria_look_like_document("some criteria", "", _DeadBackend()) is False


def test_it_classifies_the_combined_must_and_nice_text() -> None:
    b = _Backend("معايير_فرز")
    criteria_look_like_document("a must line", "a nice line", b)
    assert b.request is not None
    assert "a must line" in b.request.prompt
    assert "a nice line" in b.request.prompt
