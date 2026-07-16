"""Use-case: did the recruiter paste a DOCUMENT into the criteria box by mistake? (ADR-0022)

A length rule cannot answer this — a real criterion can be long, several criteria can share a line,
and a document pasted with newlines is all-short-lines. Type is SEMANTIC, so the model decides
(measured: it tells a criteria list from a CV/JD regardless of length or line structure). This is a
warning only: it never blocks or edits the human's criteria (INV-8). It runs at prepare, on the
combined must+nice text the human entered — untrusted, so sanitised and fenced (INV-9).

Free generation + a marker parse, not a grammar: forcing an immediate label makes a small model
wrong (the whole ADR lesson), so the model reasons first and ends with an underscore token that
never appears in its reasoning prose. On any model failure this returns False (proceed) — the guard
is an assist, and the human still reviews every criterion on the confirm screen.
"""

from __future__ import annotations

import logging
from importlib.resources import files

from ghirbal.application.ports.inference import InferenceBackend, InferenceRequest
from ghirbal.domain.cv import sanitize_untrusted
from ghirbal.domain.errors import GhirbalError

logger = logging.getLogger(__name__)

_PLACEHOLDER = "{{CRITERIA_TEXT}}"
_TEMPLATE = (
    files("ghirbal").joinpath("resources/prompts/classify_criteria.v1.txt").read_text("utf-8")
)
_DOCUMENT_MARKER = "مستند_كامل"  # underscore verdict token; never in the reasoning prose
_STOP = ("<<<",)
_CLASSIFY_TOKENS = 100
_SAMPLE_CHARS = 1800  # a document's TYPE is obvious in the first lines; keeps the prompt in-context


def criteria_look_like_document(
    must_have_text: str, nice_to_have_text: str, backend: InferenceBackend
) -> bool:
    combined = f"{must_have_text}\n{nice_to_have_text}".strip()
    if not combined:
        return False
    head, tail = _TEMPLATE.split(_PLACEHOLDER, 1)
    prompt = head + sanitize_untrusted(combined[:_SAMPLE_CHARS], flatten=False) + tail
    try:
        verdict = backend.infer(
            InferenceRequest(
                prompt=prompt, grammar=None, max_tokens=_CLASSIFY_TOKENS, seed=0, stop=_STOP
            )
        )
    except GhirbalError:
        return False  # model unavailable -> proceed; the human reviews the criteria anyway
    is_document = _DOCUMENT_MARKER in verdict.text
    logger.info("event=criteria_classified looks_like_document=%s", is_document)
    return is_document
