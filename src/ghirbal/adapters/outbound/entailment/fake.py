"""In-memory entailment fakes — for tests and the port contract."""

from __future__ import annotations

from ghirbal.application.ports.entailment import (
    Entailment,
    EntailmentRequest,
    EntailmentResult,
)


class FakeEntailmentChecker:
    """Answers with a canned verdict, or per-hypothesis when a map is given."""

    def __init__(
        self,
        verdict: Entailment = Entailment.ENTAILED,
        *,
        by_hypothesis: dict[str, Entailment] | None = None,
        confidence: float = 1.0,
    ) -> None:
        self._verdict = verdict
        self._by_hypothesis = by_hypothesis or {}
        self._confidence = confidence
        self.calls: list[EntailmentRequest] = []

    def check(self, request: EntailmentRequest) -> EntailmentResult:
        self.calls.append(request)
        verdict = self._by_hypothesis.get(request.hypothesis, self._verdict)
        return EntailmentResult(verdict, self._confidence)


_MIN_WORD_LEN = 3  # shorter tokens ("of", "in") carry no signal
_OVERLAP_ENTAILED = 0.6  # share of the requirement's words the block must actually contain


class WordOverlapEntailmentChecker:
    """A crude, dependency-free stand-in: entailed iff the premise contains the hypothesis' words.

    NOT a real NLI model and never shipped as one — it exists so the grounding path can be exercised
    end to end without the 0.3B model. It says UNKNOWN, never NOT_ENTAILED, when the hypothesis has
    no usable words, so it can only ever add a review on a real disagreement (INV-4).
    """

    def check(self, request: EntailmentRequest) -> EntailmentResult:
        wanted = {w for w in request.hypothesis.lower().split() if len(w) >= _MIN_WORD_LEN}
        if not wanted:
            return EntailmentResult(Entailment.UNKNOWN)
        premise = request.premise.lower()
        ratio = sum(1 for w in wanted if w in premise) / len(wanted)
        if ratio >= _OVERLAP_ENTAILED:
            return EntailmentResult(Entailment.ENTAILED, ratio)
        return EntailmentResult(Entailment.NOT_ENTAILED, 1.0 - ratio)
