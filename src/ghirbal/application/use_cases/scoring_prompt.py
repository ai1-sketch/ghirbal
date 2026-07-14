"""Assemble the scoring prompt from the versioned asset + this request's data.

The prompt only *steers* the model (the grammar enforces the shape). Untrusted CV and
requirement text is stripped of hiding places and fenced between markers, and injected by
splitting the trusted template — never by scanning the data — so injected text cannot forge
a fence or smuggle a placeholder (INV-7). The asset is a versioned resource so the guard can
prove it asks for no number (INV-2); ``PROMPT_VERSION`` stamps provenance (INV-6).
"""

from __future__ import annotations

import re
from importlib.resources import files

from ghirbal.domain.cv import Block, strip_invisible
from ghirbal.domain.rubric import Rubric

_REQ_PLACEHOLDER = "{{REQUIREMENTS}}"
_CV_PLACEHOLDER = "{{CV_BLOCKS}}"
# A whole run of 3+ "<" -> one broken run. Matching the FULL run (greedy) leaves no
# residue that could re-form "<<<", which a single str.replace pass would (e.g. "<<<<").
_FENCE_RUN = re.compile(r"<{3,}")

# Loaded once at import from the packaged asset (a fixed constant, not external I/O).
_TEMPLATE = files("ghirbal").joinpath("resources/prompts/judge.v1.txt").read_text("utf-8")


def _sanitize(text: str) -> str:
    """Flatten to one line, strip invisibles, and break any forged data fence (INV-7)."""
    flat = strip_invisible(text).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return _FENCE_RUN.sub("< <<", flat)


def build_prompt(rubric: Rubric, blocks: tuple[Block, ...]) -> str:
    req_lines = "\n".join(f"[{_sanitize(r.id)}] {_sanitize(r.text)}" for r in rubric.requirements)
    block_lines = "\n".join(f"[{b.id}] {_sanitize(b.text)}" for b in blocks)
    head, rest = _TEMPLATE.split(_REQ_PLACEHOLDER, 1)
    mid, tail = rest.split(_CV_PLACEHOLDER, 1)
    return head + req_lines + mid + block_lines + tail
