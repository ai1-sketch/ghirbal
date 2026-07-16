"""Use-case: DRAFT screening criteria from a job description to save the human typing (ADR-0022 S4).

This is the assist behind the "اقترح معايير من الوصف" button. It is NOT part of scoring and it
creates NO rubric: it returns text to pre-fill the two criteria boxes, which the human then edits
and approves. Authorship — and therefore INV-8 — stays with the human; the model only drafts.

Free generation, not a grammar: nothing here is scored, so a malformed line is a fail-OPEN the human
simply corrects (or types over) — the opposite of the scoring path, where a cut answer fails CLOSED.
The JD is untrusted (INV-9): it is sanitised and fenced, and the human reviews every drafted line
before any of it becomes a criterion.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from importlib.resources import files

from ghirbal.application.ports.inference import InferenceBackend, InferenceRequest, StopReason
from ghirbal.domain.cv import sanitize_untrusted

logger = logging.getLogger(__name__)

_JOB_PLACEHOLDER = "{{JOB_TEXT}}"
_TEMPLATE = files("ghirbal").joinpath("resources/prompts/extract.v1.txt").read_text("utf-8")
_MAX_TOKENS = 1024  # measured: a ~40-line JD drafts ~15 criteria in ~360 tokens; ~2.5x margin


@dataclass(frozen=True)
class SuggestedCriteria:
    """Draft text for the two boxes. ``truncated`` when the model was cut off mid-draft, so the UI
    can tell the human the list may be partial (it is theirs to complete either way)."""

    must_have_text: str
    nice_to_have_text: str
    truncated: bool


def _build_prompt(jd_text: str) -> str:
    head, tail = _TEMPLATE.split(_JOB_PLACEHOLDER, 1)
    # flatten=False: the JD's line structure is exactly what lets the model tell a heading from a
    # requirement — but invisibles are stripped and any forged fence is broken (INV-7/9).
    return head + sanitize_untrusted(jd_text, flatten=False) + tail


def _split(text: str) -> tuple[str, str]:
    """Parse the model's lines into (must-have text, nice-to-have text) for the boxes.

    Lenient by design: only lines that start with the MUST/NICE marker are kept, so any preamble or
    stray prose the model adds is dropped rather than becoming a phantom criterion.
    """
    must: list[str] = []
    nice: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        upper = line.upper()
        if upper.startswith("MUST:"):
            body = line[len("MUST:") :].strip()
            if body:
                must.append(body)
        elif upper.startswith("NICE:"):
            body = line[len("NICE:") :].strip()
            if body:
                nice.append(body)
    return "\n".join(must), "\n".join(nice)


def suggest_requirements(jd_text: str, backend: InferenceBackend) -> SuggestedCriteria:
    result = backend.infer(
        InferenceRequest(
            prompt=_build_prompt(jd_text), grammar=None, max_tokens=_MAX_TOKENS, seed=0
        )
    )
    must_text, nice_text = _split(result.text)
    truncated = result.stop_reason is not StopReason.COMPLETE
    # Counts + a bool only — never the JD prose or the drafted criteria (R-PII-1).
    logger.info(
        "event=requirements_suggested must_count=%s nice_count=%s truncated=%s",
        must_text.count("\n") + 1 if must_text else 0,
        nice_text.count("\n") + 1 if nice_text else 0,
        truncated,
    )
    return SuggestedCriteria(must_text, nice_text, truncated)
