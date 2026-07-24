"""Pure quality metrics for the golden-set eval — separate from the eval's I/O so they unit-test
without a model. Three levels: DECISION accuracy (supported-vs-not, which drives the must-have-gap
the recruiter acts on), exact VERDICT accuracy (diagnostic), and ANCHOR precision — for a
supported/partial verdict, is the cited block the RIGHT one (the class of bug the GBNF grammar
cannot prevent: a real but irrelevant anchor, e.g. the founder's name-block false positive,
ADR-0014/ADR-0022). Plus a confusion table and the unassessable rate (a model that punts to
'unassessable' too often is useless)."""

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


@dataclass(frozen=True)
class AnchorObservation:
    """One supported/partial verdict weighed against the block-ids that GENUINELY support its
    requirement. ``acceptable`` is the golden label — the COMPLETE set of blocks that legitimately
    anchor this claim; an EMPTY set means no block does, so ANY citation is a false anchor (the
    founder's name-block bug, ADR-0022). ``cited`` is what the model anchored to (INV-3)."""

    requirement_id: str
    cited: tuple[str, ...]
    acceptable: frozenset[str]


def _well_anchored(observation: AnchorObservation) -> bool:
    # A supported/partial claim is honestly anchored iff it cites at least one block AND every cited
    # block genuinely supports the requirement — no name-block, no off-target real anchor (INV-3).
    # `cited` is never empty here (supported/partial require evidence), but we guard it anyway.
    return bool(observation.cited) and all(b in observation.acceptable for b in observation.cited)


@dataclass(frozen=True)
class AnchorMetrics:
    claims: int  # supported/partial verdicts on labelled reqs — the ones where the anchor matters
    clean: int  # ...that cited ONLY blocks which genuinely support the requirement
    misanchored: tuple[str, ...]  # requirement_ids whose claim cited a non-supporting block

    @property
    def precision(self) -> float:
        # Fraction of positive-fit judgments whose evidence points the recruiter at a right block,
        # and only right blocks. 1.0 == every claim is honestly anchored; the name-block bug scores
        # 0. No claims == vacuously 1.0: nothing was mis-anchored (a *missing* claim is a decision-
        # accuracy miss, measured elsewhere), so an evidence-quality gate reads clean.
        return self.clean / self.claims if self.claims else 1.0


def anchor_precision(observations: list[AnchorObservation]) -> AnchorMetrics:
    """Anchor precision over supported/partial verdicts — the measurement ADR-0014 deferred to this
    harness. The GBNF grammar guarantees an anchor is a REAL block id (INV-3 structural); it cannot
    guarantee the block actually supports the requirement. This measures exactly that residual: a
    real-but-irrelevant anchor (the ADR-0022 founder bug — 'AI Developer' backed by the candidate's
    NAME block) is the one evidence-quality failure the grammar leaves on the table."""
    misanchored = tuple(o.requirement_id for o in observations if not _well_anchored(o))
    clean = len(observations) - len(misanchored)
    return AnchorMetrics(len(observations), clean, misanchored)


def anchor_report(metrics: AnchorMetrics) -> str:
    line = f"anchor_precision  = {metrics.precision:.0%} ({metrics.clean}/{metrics.claims})"
    if metrics.misanchored:
        line += "\nmisanchored (cited a block that does not support the requirement):"
        line += "".join(f"\n  {rid}" for rid in metrics.misanchored)
    return line
