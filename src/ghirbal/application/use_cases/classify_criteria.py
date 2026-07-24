"""Use-case: did the recruiter paste a DOCUMENT into the criteria box by mistake? (ADR-0022/0023)

A length rule cannot answer this — a real criterion can be long, several criteria can share a line,
and a document pasted with newlines is all-short-lines. Type is SEMANTIC, so the model decides. It
asks the binary question the model can actually answer robustly (ADR-0023, measured): is this an
approvable LIST OF REQUIREMENTS, or SOURCE-DOCUMENT MATERIAL that would need extraction (a CV, a JD,
long prose about one person or role)? A bare qualifications list with no named person and no
advertised opening stays a requirements list, even if it mentions experience/degrees.

This module only builds the prompt; the shared wrong-box classifier runs it and reads the verdict
with an abstract marker + a strict tri-state parser (UNKNOWN / unclear / model-error all proceed). A
warning only: it never blocks or edits the human's criteria (INV-8); the human reviews each one on
the confirm screen. Runs on the combined must+nice text — untrusted, so sanitised + fenced (INV-9).
"""

from __future__ import annotations

from importlib.resources import files

from ghirbal.application.ports.inference import InferenceBackend
from ghirbal.application.use_cases.wrongbox_classify import looks_like_wrong_box
from ghirbal.domain.untrusted_text import sanitize_untrusted

_PLACEHOLDER = "{{CRITERIA_TEXT}}"
_TEMPLATE = (
    # Not a provenance-versioned asset (unlike judge/extract with PROMPT_VERSION) — loaded by a
    # literal, never stamped on a scorecard — so no ".vN" suffix (red-team F5). Edit in place.
    files("ghirbal").joinpath("resources/prompts/classify_criteria.txt").read_text("utf-8")
)
_SAMPLE_CHARS = 2000  # a document's TYPE is obvious in the first lines; keeps the prompt in-context


def criteria_look_like_document(
    must_have_text: str, nice_to_have_text: str, backend: InferenceBackend
) -> bool:
    combined = f"{must_have_text}\n{nice_to_have_text}".strip()
    if not combined:
        return False
    head, tail = _TEMPLATE.split(_PLACEHOLDER, 1)
    prompt = head + sanitize_untrusted(combined[:_SAMPLE_CHARS], flatten=False) + tail
    return looks_like_wrong_box(prompt, backend)
