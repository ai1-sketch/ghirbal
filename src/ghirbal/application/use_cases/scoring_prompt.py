"""Assemble the two scoring prompts from the versioned asset + this request's data.

The prompt only *steers* the model (the grammar enforces the shape). Untrusted CV and
requirement text is stripped of hiding places and fenced between markers, and injected by
splitting the trusted template — never by scanning the data — so injected text cannot forge
a fence or smuggle a placeholder (INV-7). The asset is a versioned resource so the guard can
prove it asks for no number (INV-2); ``PROMPT_VERSION`` stamps provenance (INV-6).

Scoring is two passes over ONE template (ADR-0022): the model first thinks aloud into the NOTES
region, then answers under the grammar with its own notes in front of it. Splitting the template at
``{{NOTES}}`` makes the answer prompt begin with EXACTLY the think prompt — prefix-compatibility is
therefore structural (the KV prefix is reused, and the passes cannot drift apart), not a comment.
"""

from __future__ import annotations

from importlib.resources import files

from ghirbal.domain.cv import FENCE_RUN, Block, strip_invisible
from ghirbal.domain.rubric import Rubric

_JD_PLACEHOLDER = "{{JD_CONTEXT}}"
_REQ_PLACEHOLDER = "{{REQUIREMENTS}}"
_CV_PLACEHOLDER = "{{CV_BLOCKS}}"
_NOTES_PLACEHOLDER = "{{NOTES}}"

# Loaded once at import from the packaged asset (a fixed constant, not external I/O).
_TEMPLATE = files("ghirbal").joinpath("resources/prompts/judge.v2.txt").read_text("utf-8")


def _sanitize(text: str) -> str:
    """Flatten to one line, strip invisibles, and break any forged data fence (INV-7).

    A run of 3+ "<" or ">" is space-separated ("<<<" -> "< < <", ">>>" -> "> > >"), so neither an
    opening nor a closing fence marker can be forged inside injected data.
    """
    flat = strip_invisible(text).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return FENCE_RUN.sub(lambda m: " ".join(m.group()), flat)


def _around_notes(rubric: Rubric, blocks: tuple[Block, ...]) -> tuple[str, str]:
    """This request's filled template, split into (head, tail) around the NOTES region.

    The JD is untrusted like any CV (INV-9): it is sanitised and stays inside its own fence, so a JD
    that tries to instruct the model is data, not a command. It sits in the head, so both passes see
    the same context — and it is part of ``rubric.version``, so the version can't promise a JD the
    prompt didn't use.
    """
    jd = _sanitize(rubric.jd_context)
    req_lines = "\n".join(f"[{_sanitize(r.id)}] {_sanitize(r.text)}" for r in rubric.requirements)
    block_lines = "\n".join(f"[{b.id}] {_sanitize(b.text)}" for b in blocks)
    head, rest = _TEMPLATE.split(_JD_PLACEHOLDER, 1)
    after_jd, rest = rest.split(_REQ_PLACEHOLDER, 1)
    mid, rest = rest.split(_CV_PLACEHOLDER, 1)
    before_notes, tail = rest.split(_NOTES_PLACEHOLDER, 1)
    return head + jd + after_jd + req_lines + mid + block_lines + before_notes, tail


def build_think_prompt(rubric: Rubric, blocks: tuple[Block, ...]) -> str:
    """Pass 1: everything up to the open NOTES fence, so the model generates INTO that region.

    It deliberately stops before the JSON instruction (which lives in the tail): asked for a verdict
    it would blurt one, and being forced to blurt is what made a gas-plant manager an "AI Developer"
    (ADR-0022). Here it has nothing to satisfy but the question.
    """
    head, _ = _around_notes(rubric, blocks)
    return head


def build_answer_prompt(rubric: Rubric, blocks: tuple[Block, ...], notes: str) -> str:
    """Pass 2: the same head, the model's own notes as DATA, then the JSON instruction.

    ``notes`` is the model's free text — the one place an instruction hidden in a CV could be
    laundered out of the data region and into the model's own voice. It is sanitised like any other
    untrusted text and stays inside the NOTES fence, which rule 4 of the asset covers explicitly.
    """
    head, tail = _around_notes(rubric, blocks)
    return head + _sanitize(notes) + tail
