"""Per-request GBNF grammar that makes an invalid or numeric judgment unrepresentable.

The grammar is the hard constraint (the prompt only steers): it fixes one JSON object
per requirement, in rubric order, with the ``requirement_id`` frozen as a literal. The
model's only choices are (a) one of the 5 verdict literals and (b) which of the CV's own
``B1..BM`` ids to cite. There is no character class, no free-string field, and no numeric
terminal anywhere — so a score/percentage/rating is *underivable* (INV-2 structural), and
an evidence anchor can only be a real block id (INV-3 structural). Output is deterministic
(INV-6). Ids are inserted as literals through a two-layer escape (JSON then GBNF, INV-7).

Verified against llama.cpp GBNF: hyphenated rule names, ``\\"``/``\\\\`` escapes, ``|``
alternation, grouped ``{m,n}`` bounded repetition (what ``_block_rules`` actually emits — the
anchor list is capped at M, never ``*``), and raw UTF-8 in string literals are all accepted.
"""

from __future__ import annotations

import json

from ghirbal.domain.cv import Block
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.value_objects import CITING_VERDICTS, NON_CITING_VERDICTS

# Derived from the enum so the grammar can never drift from the accepted verdict set. The two
# classes come from the DOMAIN (value_objects) — the same partition the resolver and the worst-case
# sizing read — so the shape produced here can never disagree with the rule the core enforces.
_CITING: tuple[str, ...] = tuple(sorted(str(v.value) for v in CITING_VERDICTS))
_NON_CITING: tuple[str, ...] = tuple(sorted(str(v.value) for v in NON_CITING_VERDICTS))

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


def _req_rule(index: int, req_id: str, *, has_blocks: bool) -> str:
    """One requirement: a citing verdict WITH anchors, or a non-citing verdict with exactly ``[]``.

    The verdict decides which evidence shape may follow, so "no evidence" plus 84 quotes is not
    merely discouraged in the prompt — it is *underivable* (INV-3, ADR-0022). With no blocks at all,
    nothing can be cited, so only the non-citing branch exists: an empty CV can reach review but can
    never be "supported" (INV-4).
    """
    head = _lit('{"' + KEY_REQUIREMENT_ID + '":' + _json_token(req_id) + ',"' + KEY_VERDICT + '":')
    mid, close = _lit(_MID), _lit("}")
    bare = f"{head} non-citing-verdict {mid} {_lit('[]')} {close}"
    if not has_blocks:
        return f"req-{index} ::= {bare}"
    return f"req-{index} ::= {head} citing-verdict {mid} blocks {close} | {bare}"


def _verdict_rules(*, has_blocks: bool) -> list[str]:
    rules = ["non-citing-verdict ::= " + " | ".join(_lit('"' + v + '"') for v in _NON_CITING)]
    if has_blocks:
        rules.append("citing-verdict ::= " + " | ".join(_lit('"' + v + '"') for v in _CITING))
    return rules


def _block_rules(blocks: tuple[Block, ...]) -> list[str]:
    # NON-EMPTY by construction: `[]` now belongs to the non-citing branch alone, so a citing
    # verdict cannot reach an empty anchor list.
    if not blocks:
        return []
    alts = " | ".join(_lit(_json_token(b.id)) for b in blocks)
    open_, comma, close = _lit("["), _lit(","), _lit("]")
    if len(blocks) == 1:
        body = f"{open_} block-id {close}"  # avoid a degenerate {0,0} bound
    else:
        # Cap total anchors at M so a repeat can't run unbounded — worst_case is then exact.
        rep = "{0," + str(len(blocks) - 1) + "}"
        body = f"{open_} block-id ( {comma} block-id ){rep} {close}"
    return [f"blocks ::= {body}", f"block-id ::= {alts}"]


def build_grammar(rubric: Rubric, blocks: tuple[Block, ...]) -> str:
    """Build the GBNF for this exact (rubric, blocks). Deterministic (INV-6)."""
    reqs = rubric.requirements
    if not reqs:
        return "root ::= " + _lit(_OPEN + _CLOSE)  # {"requirements":[]}
    has_blocks = bool(blocks)
    rules = [_root_rule(len(reqs))]
    rules += [_req_rule(i, r.id, has_blocks=has_blocks) for i, r in enumerate(reqs)]
    rules += _verdict_rules(has_blocks=has_blocks)
    rules += _block_rules(blocks)
    return "\n".join(rules)


def _item(req_id: str, verdict: str, anchors: str) -> str:
    """One requirement's JSON object — the single place its shape is written."""
    return (
        '{"'
        + KEY_REQUIREMENT_ID
        + '":'
        + _json_token(req_id)
        + ',"'
        + KEY_VERDICT
        + '":"'
        + verdict
        + '","'
        + KEY_SUPPORT_BLOCK_IDS
        + '":'
        + anchors
        + "}"
    )


def worst_case_output(rubric: Rubric, blocks: tuple[Block, ...]) -> str:
    """The longest output the grammar admits — used to size ``max_tokens`` so it never truncates.

    It takes the max over the SHAPES the grammar actually permits, from the same domain partition
    ``build_grammar`` uses — never "longest verdict + all blocks" unconditionally, which is a shape
    the coupled grammar may forbid. The two must move in lockstep or the sizing silently drifts from
    what the model can emit (ADR-0022 red-team).

    The anchor list the grammar admits is UP TO M block-ids WITH REPEATS (``block-id`` is an
    alternation, the repetition doesn't force distinctness), so the true longest is M copies of the
    LONGEST id — NOT each distinct id once, which under-counts for M>=10 (re-audit). Use the real
    bound so the "never truncates" guarantee actually holds.
    """
    shapes = [(max(_NON_CITING, key=len), "[]")]
    if blocks:
        longest_id = max((_json_token(b.id) for b in blocks), key=len)
        worst_anchors = "[" + ",".join([longest_id] * len(blocks)) + "]"
        shapes.append((max(_CITING, key=len), worst_anchors))
    items = [
        max((_item(r.id, verdict, anchors) for verdict, anchors in shapes), key=len)
        for r in rubric.requirements
    ]
    return _OPEN + ",".join(items) + _CLOSE
