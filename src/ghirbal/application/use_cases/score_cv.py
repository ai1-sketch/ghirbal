"""Use-case: score one CV's blocks against an approved rubric (ADR-0004).

The model returns per-requirement verdicts + evidence block ids only. This code
validates the anchors (INV-3), computes coverage in code (INV-2), and fails closed
to review on anything unassessable (INV-4). It never auto-rejects (INV-5), and it
refuses to run against a rubric no human approved (INV-8).
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from ghirbal.application.ports.entailment import EntailmentChecker
from ghirbal.application.ports.inference import (
    InferenceBackend,
    InferenceRequest,
    InferenceResult,
    StopReason,
)
from ghirbal.application.use_cases.grounding import grounding_findings
from ghirbal.application.use_cases.review_decision import grounding_regime, review_reasons
from ghirbal.application.use_cases.scoring_grammar import (
    KEY_REQUIREMENT_ID,
    KEY_REQUIREMENTS,
    KEY_SUPPORT_BLOCK_IDS,
    KEY_VERDICT,
    build_grammar,
    worst_case_output,
)
from ghirbal.application.use_cases.scoring_prompt import (
    PROMPT_VERSION,
    build_answer_prompt,
    build_think_prompt,
)
from ghirbal.domain.cv import Block
from ghirbal.domain.errors import InvalidBlockIds, RubricNotApproved
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.scorecard import Provenance, Scorecard, ScoredRequirement
from ghirbal.domain.untrusted_text import has_injection_markers
from ghirbal.domain.value_objects import (
    BlockId,
    CvId,
    GroundingRegime,
    RequirementId,
    RequirementResult,
    Verdict,
    compute_coverage,
    requires_evidence,
)

SCHEMA_VERSION = "4"  # provenance now includes every verdict-moving input named by INV-6
# PROMPT_VERSION now lives with the asset it versions (scoring_prompt), derived from its content
# hash so a silent prompt edit can't keep an old version (INV-6). Re-exported for callers/tests that
# import it from here.
__all__ = ["PROMPT_VERSION", "SCHEMA_VERSION", "ParsedCv", "score_cv"]

# Reasoning budget. Measured on the real model: ~26 tokens per requirement for a one-line-per-
# requirement pass, so this is a ~2x margin. Sizing it wrong is safe in BOTH directions: too small
# and the pass reports TRUNCATED and fails closed to review (S0); too large and the grammar-free
# pass simply stops when it has said its piece.
_THINK_TOKENS_FLOOR = 128
_THINK_TOKENS_PER_REQUIREMENT = 48

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Judgment:
    verdict: Verdict
    support_block_ids: tuple[BlockId, ...]


def _parse_judgments(raw: str) -> dict[RequirementId, _Judgment]:
    """Parse the model's JSON into judgments keyed by requirement id.

    The model output is untrusted: anything malformed is simply absent, so its
    requirement becomes UNASSESSABLE downstream — fail closed, never a crash (INV-4).
    """
    out: dict[RequirementId, _Judgment] = {}
    duplicated: set[RequirementId] = set()
    try:
        data: Any = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return out
    if not isinstance(data, dict):
        return out
    items: Any = cast(dict[str, Any], data).get(KEY_REQUIREMENTS)
    if not isinstance(items, list):
        return out

    for raw_item in cast(list[Any], items):
        if not isinstance(raw_item, dict):
            continue
        item = cast(dict[str, Any], raw_item)
        req_id = item.get(KEY_REQUIREMENT_ID)
        verdict_raw = item.get(KEY_VERDICT)
        if not isinstance(req_id, str) or not isinstance(verdict_raw, str):
            continue
        # The one boundary where a raw JSON string becomes a requirement id (INV-3/4, untrusted).
        req_id = RequirementId(req_id)
        try:
            verdict = Verdict(verdict_raw)
        except ValueError:
            continue
        raw_blocks = item.get(KEY_SUPPORT_BLOCK_IDS)
        blocks_src: list[Any] = cast(list[Any], raw_blocks) if isinstance(raw_blocks, list) else []
        block_ids: tuple[BlockId, ...] = tuple(BlockId(b) for b in blocks_src if isinstance(b, str))
        if req_id in out:
            duplicated.add(req_id)  # two verdicts for one requirement — ambiguous
        out[req_id] = _Judgment(verdict, block_ids)
    # A requirement answered TWICE is ambiguous: the rubric domain rejects duplicate ids outright
    # (DuplicateRequirementIds, not "silently double-count"). Drop each so it fails closed to
    # UNASSESSABLE downstream, never a silently-kept arbitrary last verdict. The per-request grammar
    # emits each id once, so this only bites a tampered / non-grammar (e.g. Fake) backend (INV-4).
    return {req_id: judgment for req_id, judgment in out.items() if req_id not in duplicated}


def _resolve(
    judgment: _Judgment | None, blocks_by_id: dict[BlockId, str]
) -> tuple[Verdict, tuple[BlockId, ...], tuple[str, ...]]:
    """Validate evidence anchors and resolve them to their block TEXT (INV-3).

    A claiming verdict needs a real anchor; the anchored text is carried so the scorecard can show
    the applicant's actual claim, not an opaque id.
    """
    if judgment is None:
        return Verdict.UNASSESSABLE, (), ()
    # Dedup while preserving order — the grammar permits a repeated block id, which would otherwise
    # render the same quote to the reviewer twice (core review, LOW). Coverage is verdict-based, so
    # this is presentation-only.
    valid = tuple(dict.fromkeys(b for b in judgment.support_block_ids if b in blocks_by_id))
    # The SAME domain rule the grammar enforces at generation time (requires_evidence), applied
    # here at validation time — so a backend without a grammar, or a tampered payload, cannot
    # smuggle in a claim with nothing behind it. An unanchored claim is a question, not a claim.
    if requires_evidence(judgment.verdict) and not valid:
        return Verdict.UNASSESSABLE, (), ()
    # Symmetrically: a verdict that says the CV shows nothing carries no quotes, whatever it sent.
    if not requires_evidence(judgment.verdict):
        return judgment.verdict, (), ()
    quotes = tuple(blocks_by_id[b] for b in valid)
    return judgment.verdict, valid, quotes


# The grammar's output is JSON + ASCII ids, where a token is ~4 chars; halving the character count
# is a ~2x safety margin in TOKENS. The old code used `2 * len(...)` as if a character were a
# token — an 8x overshoot that asked for 47,774 tokens of an 8,192 context. Asking for too much is
# NOT free (the server has a real ceiling); asking for too little is safe, because a cut answer now
# reports stop_reason=TRUNCATED and fails closed to review (INV-4) instead of being scored.
_CHARS_PER_TOKEN = 2
# A small fixed cushion on top of the char-derived estimate so integer-division rounding and the
# ~4:1 char/token variance can't clip the closing JSON tokens into a needless TRUNCATED. Distinct
# from _THINK_TOKENS_FLOOR (the free-reasoning pass); this pads the grammar-bound ANSWER pass.
_ANSWER_TOKENS_PAD = 128


def _max_tokens(rubric: Rubric, blocks: tuple[Block, ...]) -> int:
    return len(worst_case_output(rubric, blocks)) // _CHARS_PER_TOKEN + _ANSWER_TOKENS_PAD


def _validate_block_ids(blocks: tuple[Block, ...]) -> None:
    """Reject anchors that cannot identify exactly one source block (INV-3/4)."""
    block_ids = [block.id for block in blocks]
    if any(not block_id.strip() for block_id in block_ids):
        raise InvalidBlockIds("block ids must be non-empty")
    if len(set(block_ids)) != len(block_ids):
        raise InvalidBlockIds("block ids must be unique")


def _judgments(result: InferenceResult, rubric: Rubric) -> dict[RequirementId, _Judgment]:
    """The model's judgments — or NOTHING if the answer cannot be trusted as whole (INV-4).

    Two ways an answer is unusable, and both must reach the human:
    - it never finished (``stop_reason`` is not COMPLETE). A cut answer is not a cheap answer, it is
      an UNKNOWN one. Until now this was caught only by accident — the grammar forces EOS, so a cut
      JSON failed to parse. That accident does not cover a free-generation phase (ADR-0022), so the
      check is explicit here.
    - it finished but is unparseable.
    Returning nothing makes every requirement UNASSESSABLE downstream — which IS the review path.
    """
    if result.stop_reason is not StopReason.COMPLETE:
        logger.warning(
            "event=model_output_incomplete rubric_version=%s stop_reason=%s requirement_count=%s",
            rubric.version,
            result.stop_reason.value,
            len(rubric.requirements),
        )
        return {}
    judgments = _parse_judgments(result.text)
    if not judgments and rubric.requirements:
        # The model returned nothing usable — every requirement becomes UNASSESSABLE (fail closed).
        # Log a content-free digest (never the raw output, R-PII-1) to diagnose garbage output.
        # Derive the scalars OUTSIDE the log call so the taint-gate never sees `result.text`.
        raw_len = len(result.text)
        raw_sha8 = hashlib.sha256(result.text.encode("utf-8", "replace")).hexdigest()[:8]
        logger.warning(
            "event=model_output_unparseable rubric_version=%s requirement_count=%s "
            "raw_len=%s raw_sha8=%s",
            rubric.version,
            len(rubric.requirements),
            raw_len,
            raw_sha8,
        )
    return judgments


@dataclass(frozen=True)
class _Outcome:
    # Mapping, not dict: the frozen shell then holds a read-only view, so immutability is type-level
    # (never mutated after construction), matching grounding.py's Sequence discipline (F248).
    judgments: Mapping[RequirementId, _Judgment]
    result: InferenceResult  # whichever pass ran last — it carries the provenance (INV-6)
    laundered_reasoning: bool


# The think prompt ends at "<<<NOTES>>>", so the model generates INTO the notes region. Stop it the
# instant it tries to write a fence marker: a small model does not emit EOS after its notes — it
# echoes the whole template and hits the token ceiling, reporting TRUNCATED even after reasoning
# correctly. Measured: without this a clear "senior Python developer" came back unassessable (S0
# rightly discards a truncated reasoning pass); with it the model stops at ~15 tokens, clean.
_THINK_STOP = ("<<<",)


def _think(rubric: Rubric, blocks: tuple[Block, ...], backend: InferenceBackend) -> InferenceResult:
    """Pass 1: no grammar, nothing to satisfy — the question, room to answer, and a stop fence."""
    return backend.infer(
        InferenceRequest(
            prompt=build_think_prompt(rubric, blocks),
            grammar=None,
            max_tokens=_THINK_TOKENS_FLOOR
            + _THINK_TOKENS_PER_REQUIREMENT * len(rubric.requirements),
            seed=0,
            stop=_THINK_STOP,
        )
    )


def _judge(rubric: Rubric, blocks: tuple[Block, ...], backend: InferenceBackend) -> _Outcome:
    """Think, then answer — the whole model interaction, and the only place it happens.

    Forcing the verdict to be the ~12th token the model ever emits is what produced confident
    nonsense; given room to think first, the same model reasons correctly (ADR-0022). The grammar
    still binds the ANSWER, so INV-2 (no number is derivable) and INV-3 (an anchor is a real block
    id) are untouched — the reasoning text is never parsed for a value, never stored, never quoted,
    and never logged (R-PII-1).
    """
    notes = _think(rubric, blocks, backend)
    if notes.stop_reason is not StopReason.COMPLETE:
        # A cut thought is not a cheap thought — it is an unknown one. Do NOT spend a second pass
        # deriving a confident verdict from half an argument: that is exactly how a truncated
        # reasoning pass would resurrect a silent, wrong score (S0 exists for this).
        logger.warning(
            "event=reasoning_incomplete rubric_version=%s stop_reason=%s requirement_count=%s",
            rubric.version,
            notes.stop_reason.value,
            len(rubric.requirements),
        )
        return _Outcome({}, notes, laundered_reasoning=False)
    if not notes.text.strip():
        # A COMPLETE stop with an EMPTY notes region is NOT deliberation — it is a blurt in disguise
        # (F018). A small model whose first token re-echoes the fence (`_THINK_STOP`) stops COMPLETE
        # at zero content; accepting it would run pass 2 against no reasoning at all — exactly the
        # grammar-at-the-commit-point regime ADR-0022 measured as the 39.5% root cause ("the verdict
        # ≈ the 12th token the model ever generates"). An empty thought is as unusable as a cut one,
        # so it takes the SAME fail-closed-to-review branch — never a scored blurt (INV-4). A
        # distinct event keeps the regression observable, since stop_reason is COMPLETE.
        logger.warning(
            "event=reasoning_empty rubric_version=%s requirement_count=%s",
            rubric.version,
            len(rubric.requirements),
        )
        return _Outcome({}, notes, laundered_reasoning=False)
    # The model's own voice is the one channel that can carry an instruction OUT of the fenced data
    # region. Sanitising + re-fencing it neutralises the text; flagging it means a CV that tried
    # still reaches a human (INV-9). Detection here is best-effort — see ADR-0022 on what we do NOT
    # detect — but the grammar bounds the worst case to a flipped verdict.
    laundered = has_injection_markers(notes.text)
    answer = backend.infer(
        InferenceRequest(
            prompt=build_answer_prompt(rubric, blocks, notes.text),
            grammar=build_grammar(rubric, blocks),  # the hard constraint (INV-2/3/7)
            max_tokens=_max_tokens(rubric, blocks),
            seed=0,
        )
    )
    return _Outcome(_judgments(answer, rubric), answer, laundered_reasoning=laundered)


def _provenance(
    result: InferenceResult,
    rubric: Rubric,
    regime: GroundingRegime,
    extractor: str,
    input_hash: str,
) -> Provenance:
    """Stamp every verdict-moving input onto the card so the score is reproducible (INV-6).

    Its own unit so score_cv orchestrates rather than also assembling the 12-field record
    (R-CODE-5) — mirrors review_decision.review_reasons. Behaviour is identical to the inline
    construction it replaced; ``regime`` is passed in already computed so it stays at four inputs.
    """
    return Provenance(
        model_id=result.model_id,
        model_sha256=result.model_sha256,
        rubric_version=rubric.version,
        prompt_version=PROMPT_VERSION,
        schema_version=SCHEMA_VERSION,
        model_trust=result.model_trust,  # carry the backend's honesty about its own hash (INV-6)
        grounding=regime,
        model_quantization=result.model_quantization,
        llama_cpp_build=result.llama_cpp_build,
        extractor=extractor,
        input_hash=input_hash,
    )


@dataclass(frozen=True)
class ParsedCv:
    """One cohesive scoring input, replacing score_cv's eight loose parameters (F090).

    The CV's identity, its blocks, and the provenance the ingest step already knows are one thing —
    the parsed CV — so they travel as one value and drop the PLR0913 waiver (R-CODE-5). Frozen, so a
    scored input can't mutate mid-run; the defaults mirror the old parameter defaults, so a bare
    ``ParsedCv(cv_id, blocks)`` scores byte-identically to the old positional call.
    """

    cv_id: str  # the CV identity; becomes a CvId at the Scorecard boundary (score_cv's return)
    blocks: tuple[Block, ...]
    injection_suspected: bool = False  # a DETECTED CV-text attack (INV-9); False if unchecked
    extractor: str = "unknown"  # which parser produced the blocks — provenance (INV-6)
    input_hash: str = "unknown"  # sha256 of the source bytes — provenance (INV-6)


def score_cv(
    parsed: ParsedCv,
    rubric: Rubric,
    backend: InferenceBackend,
    *,
    entailment: EntailmentChecker | None = None,
) -> Scorecard:
    if not rubric.approved:
        logger.warning("event=rubric_not_approved rubric_version=%s", rubric.version)  # INV-8
        raise RubricNotApproved(rubric.version)

    _validate_block_ids(parsed.blocks)
    blocks_by_id = {b.id: b.text for b in parsed.blocks}
    outcome = _judge(rubric, parsed.blocks, backend)
    result = outcome.result

    scored: list[ScoredRequirement] = []
    coverage_inputs: list[RequirementResult] = []
    for req in rubric.requirements:
        verdict, anchors, quotes = _resolve(outcome.judgments.get(req.id), blocks_by_id)
        scored.append(ScoredRequirement(req.id, verdict, anchors, quotes))
        coverage_inputs.append(RequirementResult(req.id, req.category, verdict, req.weight))

    coverage = compute_coverage(coverage_inputs)
    # Three ways untrusted text can have tried to steer this judgment: the CV (caught at parse), the
    # model's own reasoning (S2), and the JD itself — which reaches EVERY CV in the batch, so its
    # flag rides with the rubric rather than being re-derived per CV (INV-9).
    injection_suspected = (
        parsed.injection_suspected or outcome.laundered_reasoning or rubric.injection_suspected
    )
    # The one thing an injection can still steal is a flipped verdict, so ask a model with no
    # instruction surface whether each claim's own cited text entails it (ADR-0027). It only ever
    # ADDS a review: verdicts and the number are untouched (INV-2), and no checker => a no-op.
    grounding = grounding_findings(scored, rubric, entailment)
    # Compute the review CAUSES once, then derive the bool from them — one source, so the durable
    # per-card record (F053) and the needs_review flag can never disagree. Persisting the causes
    # turns the tool's own detection into evidence the reviewer can act on, instead of one bit that
    # cannot tell an injection attempt apart from an unassessable requirement (INV-4).
    reasons = review_reasons(injection_suspected, grounding, coverage, scored)
    needs_review = bool(reasons)
    if needs_review:
        # One consolidated fail-closed signal per flagged candidate — the primary WARNING to grep
        # (INV-4). Reasons as flags/counts; never the CV text or the offending injection payload.
        logger.warning(
            "event=needs_review rubric_version=%s injection=%s percent_none=%s "
            "must_have_gap=%s unassessable=%s ungrounded=%s grounding_errors=%s",
            rubric.version,
            injection_suspected,
            coverage.percent is None,
            coverage.must_have_gap,
            coverage.unassessable,
            len(grounding.ungrounded_requirement_ids),  # a COUNT, never the text (R-PII-1)
            len(grounding.errored_requirement_ids),
        )
    # The checker OBJECT's presence, never a config value — an in-process fact env cannot forge,
    # exactly as `verified` is (INV-6, red-team). Records whether claiming checks ran without an
    # execution error; deliberate UNKNOWN abstentions do not degrade the regime.
    regime = grounding_regime(entailment, grounding)
    provenance = _provenance(result, rubric, regime, parsed.extractor, parsed.input_hash)
    # The CV identity becomes part of the durable domain record here (str -> CvId): the fresh-score
    # sibling of serde._parse, which wraps the stored cv_id at the same Scorecard boundary.
    return Scorecard(CvId(parsed.cv_id), tuple(scored), coverage, provenance, needs_review, reasons)
