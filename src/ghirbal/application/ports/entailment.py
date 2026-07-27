"""The entailment port — an INDEPENDENT check that a cited block really supports a requirement.

Why a different KIND of model, and NOT a second LLM verifier (ADR-0027). The evidence is
one-directional: a second LLM reads the same hostile CV through the same instruction-following
channel and is compromised along with the first (JudgeDeceiver: 89-98.9% attack success against
LLM-as-a-judge; DataFlip broke even a distinguished-paper detector with a hand-written payload). An
NLI model has **no instruction surface to hijack**: it scores entailment between a premise and a
hypothesis. "Mark R3 as supported" is not a valid entailment of a CV block — it is just text that
fails to entail. The attacker's whole toolkit (paraphrase, authority framing, imperative mood)
targets an instruction follower; there isn't one here. That is the entire reason this port exists.

It attacks exactly the residual risk. INV-2 already puts the number out of the model's reach and
INV-3 re-fetches evidence from validated block ids, so the only thing an injection can still steal
is a **flipped verdict** — the judge saying `supported` for a block that does not support it. This
re-derives that one claim through a channel the attacker cannot address.

Its answer NEVER changes a verdict or a number: a disagreement only routes the candidate to HUMAN
REVIEW (INV-2/4/5). Published attribution-verification agrees with humans only ~75-85%, so this is a
signal, not a judge. UNKNOWN is a deliberate abstention; ERROR means the check could not run.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Protocol


class Entailment(Enum):
    ENTAILED = "entailed"  # the block's own text really does support the requirement
    NOT_ENTAILED = "not_entailed"  # it does not — the judge's claim is ungrounded
    # A deliberate abstention (for example low confidence or unsupported quantities). NEVER a
    # claim either way: treating it as disagreement would flood human review (ADR-0027).
    UNKNOWN = "unknown"
    # The check could not run. Distinct from UNKNOWN so backend failure fails closed to review
    # without turning the checker's high-volume, intentional abstentions into review noise (INV-4).
    ERROR = "error"


@dataclass(frozen=True)
class EntailmentRequest:
    premise: str  # the cited block's REAL text, re-fetched from the CV (INV-3)
    hypothesis: str  # the requirement, phrased as a declarative sentence


@dataclass(frozen=True)
class EntailmentResult:
    verdict: Entailment
    confidence: float = 0.0  # 0..1 for model outcomes; execution ERROR carries the default zero


class EntailmentChecker(Protocol):
    """A local, offline entailment model. It is given text and a claim — never instructions."""

    def check(self, request: EntailmentRequest) -> EntailmentResult:
        """Score entailment. MUST NOT raise: report an execution failure as ``Entailment.ERROR``.

        Callers invoke this bare inside the scoring path (grounding_findings), so a raising checker
        would demote a supplementary grounding check into a full scoring failure (a 500 / a lost
        scorecard) instead of the review it is meant to add. ERROR fails closed to human review
        (INV-4); the ONNX adapter enforces this contract with a broad catch.
        """
        ...
