"""The model tells a criteria list from a pasted document by TYPE, not length (ADR-0022/0023).

classify_criteria only builds the prompt; the shared wrong-box classifier reads the verdict (an
abstract marker + strict tri-state parse). Here we prove the delegation: a document verdict flags, a
list verdict does not, empty text never calls the model, and a model failure fails open (INV-8).
Marker convention: خيار_أ = a requirements list (proceed), خيار_ب = source-document material (warn).
"""

from __future__ import annotations

from pathlib import Path

from ghirbal.application.ports.inference import InferenceRequest, InferenceResult, StopReason
from ghirbal.application.use_cases.classify_criteria import criteria_look_like_document
from ghirbal.domain.errors import BackendUnavailable

_REPO = Path(__file__).resolve().parents[2]
_ASSET = _REPO / "src" / "ghirbal" / "resources" / "prompts" / "classify_criteria.txt"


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
    b = _Backend("النص قائمة متطلّبات قصيرة.\nخيار_أ")
    assert criteria_look_like_document("خبرة في Python\nقيادة فريق", "", b) is False


def test_a_pasted_document_is_flagged() -> None:
    b = _Backend("النص سيرة شخص يصف نفسه.\nخيار_ب")
    assert criteria_look_like_document("الاسم: خالد. خبرتي 10 سنوات...", "", b) is True


def test_an_unclear_verdict_proceeds() -> None:
    # No standalone marker -> UNKNOWN -> proceed (fail-open); the human still reviews on screen.
    b = _Backend("لستُ متأكّدًا من نوع هذا النصّ")
    assert criteria_look_like_document("خبرة في Python", "", b) is False


def test_empty_criteria_never_calls_the_model() -> None:
    b = _Backend("خيار_ب")  # would flag — but must not even be called
    assert criteria_look_like_document("   ", "  ", b) is False
    assert b.request is None


def test_a_model_failure_fails_open() -> None:
    # The guard is an assist; on model failure, proceed — the human reviews the criteria anyway.
    assert criteria_look_like_document("some criteria", "", _DeadBackend()) is False


def test_it_classifies_the_combined_must_and_nice_text() -> None:
    b = _Backend("قائمة.\nخيار_أ")
    criteria_look_like_document("a must line", "a nice line", b)
    assert b.request is not None
    assert "a must line" in b.request.prompt
    assert "a nice line" in b.request.prompt


def test_asset_has_the_placeholder_exactly_once() -> None:
    # Mirrors the judge.v2 pin (test_scoring_prompt.py, ADR-0029): a dropped placeholder is a bare
    # ValueError from str.split at REQUEST time; a duplicated one silently leaks the literal
    # placeholder into the prompt. Pin the packaged asset so either fails in CI instead.
    text = _ASSET.read_text("utf-8")
    assert text.count("{{CRITERIA_TEXT}}") == 1
