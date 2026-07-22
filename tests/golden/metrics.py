"""Pure quality metrics for the golden-set eval — separate from the eval's I/O so they unit-test
without a model. Two levels: DECISION accuracy (supported-vs-not, which drives the must-have-gap the
recruiter acts on) and exact VERDICT accuracy (diagnostic), plus a confusion table and the
unassessable rate (a model that punts to 'unassessable' too often is useless)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

_SUPPORTED = "supported"


@dataclass(frozen=True)
class GoldenMetrics:
    total: int
    verdict_correct: int  # exact expected == predicted
    decision_correct: int  # supported-vs-not agrees (the decision that matters)
    unassessable: int
    false_supported: int  # predicted `supported` where truth is NOT supported — the harmful error
    confusion: dict[tuple[str, str], int]  # (expected, predicted) -> count

    @property
    def verdict_accuracy(self) -> float:
        return self.verdict_correct / self.total if self.total else 0.0

    @property
    def decision_accuracy(self) -> float:
        return self.decision_correct / self.total if self.total else 0.0

    @property
    def unassessable_rate(self) -> float:
        return self.unassessable / self.total if self.total else 0.0

    @property
    def false_supported_rate(self) -> float:
        # The ONE direction that harms a candidate: a gap sold as a match (the ADR-0022 bug). The
        # forgiving decision_accuracy averages it away, so it gets its own metric + hard gate.
        return self.false_supported / self.total if self.total else 0.0


def score(pairs: list[tuple[str, str]]) -> GoldenMetrics:
    """pairs = [(expected, predicted), ...]; `supported` is the decision boundary."""
    verdict_correct = sum(1 for exp, pred in pairs if exp == pred)
    decision_correct = sum(1 for exp, pred in pairs if (exp == _SUPPORTED) == (pred == _SUPPORTED))
    unassessable = sum(1 for _, pred in pairs if pred == "unassessable")
    false_supported = sum(1 for exp, pred in pairs if pred == _SUPPORTED and exp != _SUPPORTED)
    confusion = dict(Counter(pairs))
    return GoldenMetrics(
        len(pairs), verdict_correct, decision_correct, unassessable, false_supported, confusion
    )


def report(metrics: GoldenMetrics) -> str:
    lines = [
        f"decision_accuracy = {metrics.decision_accuracy:.0%} "
        f"({metrics.decision_correct}/{metrics.total})",
        f"verdict_accuracy  = {metrics.verdict_accuracy:.0%} "
        f"({metrics.verdict_correct}/{metrics.total})",
        f"false_supported   = {metrics.false_supported_rate:.0%} "
        f"({metrics.false_supported}/{metrics.total})",
        f"unassessable_rate = {metrics.unassessable_rate:.0%}",
        "confusion (expected -> predicted):",
    ]
    lines += [f"  {exp} -> {pred}: {n}" for (exp, pred), n in sorted(metrics.confusion.items())]
    return "\n".join(lines)
