"""A verdict decides whether evidence may follow it — structurally (INV-3, ADR-0022 S1).

The model once returned `unsupported` citing ALL 84 blocks: 84 quotes under a negative verdict, and
63.8s of generation burned on the dump. The judge prompt had always SAID "unsupported -> cite no
blocks"; nothing enforced it. These pin the enforcement, and that the three consumers of the rule —
the grammar, the worst-case sizing, and the resolver — read ONE definition.
"""

from __future__ import annotations

import dataclasses

from ghirbal.application.use_cases.rubric_inputs import must_have_drafts
from ghirbal.application.use_cases.score_cv import _Judgment, _resolve
from ghirbal.application.use_cases.scoring_grammar import build_grammar, worst_case_output
from ghirbal.domain.cv import Block, segment_blocks
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.rubric_assembly import assemble_rubric
from ghirbal.domain.value_objects import (
    CITING_VERDICTS,
    NON_CITING_VERDICTS,
    BlockId,
    Verdict,
    requires_evidence,
)


def _rubric(text: str = "خبرة في Python") -> Rubric:
    return dataclasses.replace(assemble_rubric(must_have_drafts(text)), approved=True)


_BLOCKS = segment_blocks("Ahmad Ali\n\nSenior Python developer.")


def test_the_partition_is_total_and_disjoint_by_construction() -> None:
    # A verdict added to the enum tomorrow can never silently become unrepresentable in the
    # grammar: NON_CITING is derived as "everything else", so it lands there and cites nothing.
    assert set(Verdict) == CITING_VERDICTS | NON_CITING_VERDICTS
    assert not (CITING_VERDICTS & NON_CITING_VERDICTS)


def test_the_partition_matches_the_prompt_we_ship() -> None:
    # the shipped judge prompt (judge.v2.txt): supported/partial/contradicted "cite at least one
    # block id"; unsupported/unassessable "cite no blocks". The code must say what the prompt says.
    assert {Verdict.SUPPORTED, Verdict.PARTIAL, Verdict.CONTRADICTED} == CITING_VERDICTS
    assert {Verdict.UNSUPPORTED, Verdict.UNASSESSABLE} == NON_CITING_VERDICTS
    assert requires_evidence(Verdict.SUPPORTED)
    assert not requires_evidence(Verdict.UNSUPPORTED)


def _defines(grammar: str, rule: str) -> bool:
    # Substring checks lie here: "citing-verdict" is inside "non-citing-verdict". Match the rule
    # DEFINITION at the start of its own line.
    return any(line.startswith(f"{rule} ::=") for line in grammar.splitlines())


def test_a_negative_verdict_can_only_be_followed_by_an_empty_list() -> None:
    grammar = build_grammar(_rubric(), _BLOCKS)
    assert _defines(grammar, "non-citing-verdict")
    assert _defines(grammar, "citing-verdict")
    # The non-citing branch is welded to a literal [] — no other anchor shape can follow it.
    assert r'non-citing-verdict ",\"support_block_ids\":" "[]"' in grammar
    # `blocks` is non-empty by construction — "[]" is no longer reachable from a citing verdict.
    assert 'blocks ::= "[" block-id' in grammar


def test_an_empty_cv_cannot_be_supported() -> None:
    # Nothing to cite => the citing branch must not exist, or the grammar would reference an
    # undefined `blocks` rule. An empty CV can reach review; it can never reach "supported" (INV-4).
    grammar = build_grammar(_rubric(), ())
    assert not _defines(grammar, "citing-verdict")
    assert _defines(grammar, "non-citing-verdict")
    assert not _defines(grammar, "blocks")
    assert not _defines(grammar, "block-id")


def test_worst_case_takes_the_max_over_legal_shapes() -> None:
    # It must be derived from the shapes the grammar permits. With blocks, the longest legal item
    # is a citing verdict + every block; with none, only a bare item is legal.
    rubric = _rubric()
    with_blocks = worst_case_output(rubric, _BLOCKS)
    assert "B1" in with_blocks  # a citing verdict may cite everything
    empty = worst_case_output(rubric, ())
    assert "[]" in empty and "B1" not in empty  # nothing citable => the bare shape is the max
    assert len(empty) < len(with_blocks)


def test_worst_case_never_pairs_a_non_citing_verdict_with_blocks() -> None:
    # The old code paired the longest verdict with ALL blocks unconditionally — a shape the coupled
    # grammar forbids. `unassessable` (12 chars) ties `contradicted` for longest, so the naive
    # version could emit an unassessable citing every block: output the model cannot produce.
    worst = worst_case_output(_rubric(), _BLOCKS)
    assert '"unassessable","support_block_ids":["B1"' not in worst
    assert '"unsupported","support_block_ids":["B1"' not in worst


def test_resolver_drops_anchors_from_a_negative_verdict() -> None:
    # Defence in depth for a backend with no grammar, or a tampered payload: the resolver applies
    # the same rule, so a "no evidence" verdict can never carry quotes to the reviewer.
    by_id = {b.id: b.text for b in _BLOCKS}
    judgment = _Judgment(Verdict.UNSUPPORTED, (BlockId("B1"), BlockId("B2")))
    verdict, anchors, quotes = _resolve(judgment, by_id)
    assert verdict is Verdict.UNSUPPORTED
    assert anchors == () and quotes == ()


def test_resolver_downgrades_an_unanchored_claim() -> None:
    by_id: dict[BlockId, str] = {b.id: b.text for b in _BLOCKS}
    for verdict in sorted(CITING_VERDICTS, key=lambda v: v.value):
        resolved, anchors, quotes = _resolve(_Judgment(verdict, ()), by_id)
        assert resolved is Verdict.UNASSESSABLE, verdict
        assert anchors == () and quotes == ()


def test_a_fabricated_block_id_is_not_evidence() -> None:
    by_id: dict[BlockId, str] = {b.id: b.text for b in _BLOCKS}
    resolved, _, _ = _resolve(_Judgment(Verdict.SUPPORTED, (BlockId("B999"),)), by_id)
    assert resolved is Verdict.UNASSESSABLE  # an anchor that doesn't exist anchors nothing (INV-3)


def test_blocks_are_addressable() -> None:
    assert all(isinstance(b, Block) for b in _BLOCKS)
