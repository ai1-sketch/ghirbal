"""score_cv builds + passes the grammar, and a conforming output resolves correctly (ADR-0014).

No model is used: a capturing fake returns hand-written grammar-conforming JSON and records
the request, so both the wiring (the once-inert grammar is now passed) and resolution are checked.
"""

from __future__ import annotations

import hashlib

from ghirbal.application.ports.inference import InferenceRequest, InferenceResult, StopReason
from ghirbal.application.use_cases.score_cv import PROMPT_VERSION, ParsedCv, score_cv
from ghirbal.application.use_cases.scoring_grammar import worst_case_output
from ghirbal.application.use_cases.scoring_prompt import _TEMPLATE
from ghirbal.domain.cv import Block
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import (
    BlockId,
    RequirementCategory,
    RequirementId,
    RubricVersion,
    Verdict,
)


class CapturingBackend:
    def __init__(self, canned: str) -> None:
        self._canned = canned
        self.request: InferenceRequest | None = None

    def infer(self, request: InferenceRequest) -> InferenceResult:
        self.request = request
        # COMPLETE is honest: canned text is whole. The default is UNKNOWN so that a double which
        # stays silent fails closed rather than implying a finished answer (INV-4).
        return InferenceResult(
            text=self._canned,
            model_id="fake",
            model_sha256="0" * 64,
            stop_reason=StopReason.COMPLETE,
        )

    def health(self) -> bool:
        return True


def _rubric(*ids: str) -> Rubric:
    reqs = tuple(
        Requirement(RequirementId(i), f"text for {i}", RequirementCategory.MUST_HAVE) for i in ids
    )
    return Rubric(reqs, RubricVersion("v1"), approved=True)


def _blocks(n: int) -> tuple[Block, ...]:
    return tuple(Block(BlockId(f"B{i}"), f"block {i} text") for i in range(1, n + 1))


def test_score_cv_now_builds_and_passes_the_grammar() -> None:
    rubric, blocks = _rubric("R1", "R2"), _blocks(3)
    backend = CapturingBackend("{}")
    score_cv(ParsedCv("cv1", blocks), rubric, backend)

    request = backend.request
    assert request is not None
    assert request.grammar is not None  # was inert (None) before ADR-0014 — the live-bug fix
    assert "block-id ::=" in request.grammar
    assert r'"\"supported\""' in request.grammar
    assert request.seed == 0
    # Pin the INTENT, not the arithmetic (this used to assert the buggy formula itself): the budget
    # must cover the grammar's worst-case answer in TOKENS — JSON + ASCII ids run ~4 chars/token.
    assert request.max_tokens >= len(worst_case_output(rubric, blocks)) // 4


def test_token_budget_never_treats_a_character_as_a_token() -> None:
    # The regression that actually bit, at the scale it bit: 42 requirements x 84 blocks made the
    # `2 * len(worst_case)` ask for 47,774 tokens of an 8,192 context. The budget must scale with
    # TOKENS, so at scale it lands well below the character count. (A too-SMALL budget is safe now:
    # a cut answer reports stop_reason=TRUNCATED and fails closed to review — INV-4.)
    rubric, blocks = _rubric(*(f"R{i}" for i in range(1, 43))), _blocks(84)
    backend = CapturingBackend("{}")
    score_cv(ParsedCv("cv1", blocks), rubric, backend)

    request = backend.request
    assert request is not None
    worst_chars = len(worst_case_output(rubric, blocks))
    assert request.max_tokens < worst_chars  # never the chars-as-tokens overshoot
    assert request.max_tokens >= worst_chars // 4  # but still covers the worst case


def test_conforming_output_resolves_to_the_intended_scorecard() -> None:
    rubric = Rubric(
        (
            Requirement(RequirementId("R1"), "backend experience", RequirementCategory.MUST_HAVE),
            Requirement(RequirementId("R2"), "python", RequirementCategory.NICE_TO_HAVE),
        ),
        RubricVersion("v1"),
        approved=True,
    )
    blocks = (
        Block(BlockId("B1"), "senior developer since 2019"),
        Block(BlockId("B2"), "built data pipelines"),
        Block(BlockId("B3"), "led a team of five"),
    )
    out = (
        '{"requirements":['
        '{"requirement_id":"R1","verdict":"supported","support_block_ids":["B1","B3"]},'
        '{"requirement_id":"R2","verdict":"unsupported","support_block_ids":[]}]}'
    )
    card = score_cv(ParsedCv("cv1", blocks), rubric, CapturingBackend(out))
    by_id = {s.requirement_id: s for s in card.scored}
    assert by_id[RequirementId("R1")].verdict is Verdict.SUPPORTED
    assert by_id[RequirementId("R1")].evidence_block_ids == (BlockId("B1"), BlockId("B3"))
    assert by_id[RequirementId("R1")].evidence_quotes == (
        "senior developer since 2019",
        "led a team of five",
    )
    assert by_id[RequirementId("R2")].verdict is Verdict.UNSUPPORTED
    assert card.provenance.prompt_version == PROMPT_VERSION  # bumped to 3 by ADR-0022 (think first)


def test_prompt_version_is_bound_to_the_asset_content() -> None:
    # PROMPT_VERSION is a regime prefix + a hash of judge.v2.txt, so an edit to the prompt cannot
    # keep an old version and silently break INV-6 comparability (red-team). Recompute it here.
    expected = "3." + hashlib.sha256(_TEMPLATE.encode("utf-8")).hexdigest()[:8]
    assert expected == PROMPT_VERSION


def test_positive_without_anchor_downgrades_to_unassessable() -> None:
    out = '{"requirements":[{"requirement_id":"R1","verdict":"supported","support_block_ids":[]}]}'
    card = score_cv(ParsedCv("cv1", _blocks(2)), _rubric("R1"), CapturingBackend(out))
    assert card.scored[0].verdict is Verdict.UNASSESSABLE


def test_fabricated_block_id_is_dropped_to_unassessable() -> None:
    out = (
        '{"requirements":[{"requirement_id":"R1","verdict":"supported",'
        '"support_block_ids":["B99"]}]}'
    )
    card = score_cv(ParsedCv("cv1", _blocks(2)), _rubric("R1"), CapturingBackend(out))
    assert card.scored[0].verdict is Verdict.UNASSESSABLE
