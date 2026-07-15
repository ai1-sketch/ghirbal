"""Per-request GBNF grammar that makes an invalid or numeric judgment unrepresentable.

The grammar is the hard constraint (the prompt only steers): it fixes one JSON object
per requirement, in rubric order, with the ``requirement_id`` frozen as a literal. The
model's only choices are (a) one of the 5 verdict literals and (b) which of the CV's own
``B1..BM`` ids to cite. There is no character class, no free-string field, and no numeric
terminal anywhere — so a score/percentage/rating is *underivable* (INV-2 structural), and
an evidence anchor can only be a real block id (INV-3 structural). Output is deterministic
(INV-6). Ids are inserted as literals through a two-layer escape (JSON then GBNF, INV-7).

Verified against llama.cpp GBNF: hyphenated rule names, ``\\"``/``\\\\`` escapes, ``|``
alternation, group ``*`` repetition, and raw UTF-8 in string literals are all accepted.
"""

from __future__ import annotations

import json

from ghirbal.domain.cv import Block
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.value_objects import Verdict

# Derived from the enum so the grammar can never drift from the accepted verdict set.
_VERDICTS: tuple[str, ...] = tuple(str(v.value) for v in Verdict)

# The model-output JSON key contract — ONE definition, so the grammar that PRODUCES these keys and
# score_cv that PARSES them can never drift apart (SSOT audit). score_cv imports these names.
KEY_REQUIREMENTS = "requirements"
KEY_REQUIREMENT_ID = "requirement_id"
KEY_VERDICT = "verdict"
KEY_SUPPORT_BLOCK_IDS = "support_block_ids"

# The fixed JSON fragments the model must emit verbatim (embedded as GBNF literals), built from the
# keys above so a key change flows to the grammar AND the parser from one place.
_OPEN = '{"' + KEY_REQUIREMENTS + '":['
_CLOSE = "]}"
_MID = ',"' + KEY_SUPPORT_BLOCK_IDS + '":'


def _lit(text: str) -> str:
    """A GBNF double-quoted terminal matching exactly ``text`` (backslash before quote)."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _json_token(value: str) -> str:
    """The exact JSON string token the model must emit for ``value`` (Arabic stays literal)."""
    return json.dumps(value, ensure_ascii=False)


def _root_rule(count: int) -> str:
    sep = " " + _lit(",") + " "
    refs = sep.join(f"req-{i}" for i in range(count))
    return "root ::= " + _lit(_OPEN) + " " + refs + " " + _lit(_CLOSE)


def _req_rule(index: int, req_id: str) -> str:
    prefix = '{"' + KEY_REQUIREMENT_ID + '":' + _json_token(req_id) + ',"' + KEY_VERDICT + '":'
    parts = [f"req-{index} ::=", _lit(prefix), "verdict", _lit(_MID), "blocks", _lit("}")]
    return " ".join(parts)


def _verdict_rule() -> str:
    return "verdict ::= " + " | ".join(_lit('"' + v + '"') for v in _VERDICTS)


def _block_rules(blocks: tuple[Block, ...]) -> list[str]:
    if not blocks:
        return [f"blocks ::= {_lit('[]')}"]
    alts = " | ".join(_lit(_json_token(b.id)) for b in blocks)
    empty, open_, comma, close = _lit("[]"), _lit("["), _lit(","), _lit("]")
    if len(blocks) == 1:
        body = f"{empty} | {open_} block-id {close}"  # avoid a degenerate {0,0} bound
    else:
        # Cap total anchors at M so a repeat can't run unbounded — worst_case is then exact.
        rep = "{0," + str(len(blocks) - 1) + "}"
        body = f"{empty} | {open_} block-id ( {comma} block-id ){rep} {close}"
    return [f"blocks ::= {body}", f"block-id ::= {alts}"]


def build_grammar(rubric: Rubric, blocks: tuple[Block, ...]) -> str:
    """Build the GBNF for this exact (rubric, blocks). Deterministic (INV-6)."""
    reqs = rubric.requirements
    if not reqs:
        return "root ::= " + _lit(_OPEN + _CLOSE)  # {"requirements":[]}
    rules = [_root_rule(len(reqs))]
    rules += [_req_rule(i, r.id) for i, r in enumerate(reqs)]
    rules.append(_verdict_rule())
    rules += _block_rules(blocks)
    return "\n".join(rules)


def worst_case_output(rubric: Rubric, blocks: tuple[Block, ...]) -> str:
    """The longest output the grammar admits — used to size ``max_tokens`` so it never truncates."""
    longest = max(_VERDICTS, key=len)
    all_blocks = "[" + ",".join(_json_token(b.id) for b in blocks) + "]"
    items = [
        '{"'
        + KEY_REQUIREMENT_ID
        + '":'
        + _json_token(r.id)
        + ',"'
        + KEY_VERDICT
        + '":"'
        + longest
        + '","'
        + KEY_SUPPORT_BLOCK_IDS
        + '":'
        + all_blocks
        + "}"
        for r in rubric.requirements
    ]
    return _OPEN + ",".join(items) + _CLOSE
