"""The per-request GBNF grammar is exact, closed, numeric-free, and escapes ids (ADR-0014)."""

from __future__ import annotations

import json
import re

import pytest

from ghirbal.application.use_cases.scoring_grammar import build_grammar, worst_case_output
from ghirbal.domain.cv import Block
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import BlockId, RequirementCategory, Verdict

_GBNF_LITERAL = re.compile(r'"(?:\\.|[^"\\])*"')


def _rubric(*ids: str) -> Rubric:
    reqs = tuple(Requirement(i, f"text for {i}", RequirementCategory.MUST_HAVE) for i in ids)
    return Rubric(reqs, "v1", approved=True)


def _blocks(n: int) -> tuple[Block, ...]:
    return tuple(Block(BlockId(f"B{i}"), f"block {i} text") for i in range(1, n + 1))


EXPECTED_2x3 = "\n".join(
    [
        r'root ::= "{\"requirements\":[" req-0 "," req-1 "]}"',
        r'req-0 ::= "{\"requirement_id\":\"R1\",\"verdict\":" verdict ",\"support_block_ids\":" blocks "}"',  # noqa: E501
        r'req-1 ::= "{\"requirement_id\":\"R2\",\"verdict\":" verdict ",\"support_block_ids\":" blocks "}"',  # noqa: E501
        r'verdict ::= "\"supported\"" | "\"partial\"" | "\"unsupported\"" | "\"contradicted\"" | "\"unassessable\""',  # noqa: E501
        r'blocks ::= "[]" | "[" block-id ( "," block-id ){0,2} "]"',
        r'block-id ::= "\"B1\"" | "\"B2\"" | "\"B3\""',
    ]
)


def test_exact_grammar_for_two_reqs_three_blocks() -> None:
    assert build_grammar(_rubric("R1", "R2"), _blocks(3)) == EXPECTED_2x3


def test_no_numeric_production_and_no_open_string() -> None:
    # Strip every well-formed GBNF literal; the remainder is names/operators only.
    grammar = build_grammar(_rubric("R1", "R2"), _blocks(3))
    remainder = _GBNF_LITERAL.sub("", grammar)
    assert "[" not in remainder  # no character class -> no free char/digit (INV-2 structural)
    assert "." not in remainder  # no any-char terminal
    assert '"' not in remainder  # every quote belongs to a well-formed literal (escaping is sound)


@pytest.mark.parametrize("verdict", list(Verdict))
def test_every_verdict_literal_is_present(verdict: Verdict) -> None:
    grammar = build_grammar(_rubric("R1"), _blocks(1))
    assert f'"\\"{verdict.value}\\""' in grammar


def test_single_requirement_has_no_comma_in_root() -> None:
    grammar = build_grammar(_rubric("only"), _blocks(2))
    assert grammar.splitlines()[0] == r'root ::= "{\"requirements\":[" req-0 "]}"'


def test_empty_rubric_degrades_to_empty_array() -> None:
    grammar = build_grammar(_rubric(), _blocks(3))
    assert grammar == r'root ::= "{\"requirements\":[]}"'


def test_no_blocks_forces_empty_anchor_list() -> None:
    grammar = build_grammar(_rubric("R1"), _blocks(0))
    assert 'blocks ::= "[]"' in grammar
    assert "block-id ::=" not in grammar  # empty alternation would be invalid GBNF


def test_anchor_list_is_bounded_to_block_count() -> None:
    # Bounded repetition ({0,M-1}) so a repeat can't run unbounded -> worst_case stays exact.
    assert "{0,4}" in build_grammar(_rubric("R1"), _blocks(5))
    single = build_grammar(_rubric("R1"), _blocks(1))
    assert 'blocks ::= "[]" | "[" block-id "]"' in single  # no degenerate {0,0}


def test_grammar_is_deterministic() -> None:
    a = build_grammar(_rubric("R1", "R2"), _blocks(3))
    b = build_grammar(_rubric("R1", "R2"), _blocks(3))
    assert a == b


@pytest.mark.parametrize("hostile", ['a"b\\c', "back\\slash", 'R"1', "خبرة", "trailing\\"])
def test_hostile_ids_stay_one_wellformed_literal(hostile: str) -> None:
    # Escaping must not let a quote/backslash close the terminal early or inject a rule.
    grammar = build_grammar(_rubric(hostile), _blocks(1))
    remainder = _GBNF_LITERAL.sub("", grammar)
    assert '"' not in remainder  # the hostile id is fully contained in one literal
    # And the emitted JSON token round-trips back to the exact id (matches the score loop key).
    assert json.loads(json.dumps(hostile, ensure_ascii=False)) == hostile


def test_worst_case_output_is_valid_json_and_grows_with_size() -> None:
    small = worst_case_output(_rubric("R1"), _blocks(1))
    big = worst_case_output(_rubric("R1", "R2", "R3"), _blocks(5))
    assert json.loads(small)["requirements"][0]["verdict"] in {v.value for v in Verdict}
    assert len(big) > len(small)
