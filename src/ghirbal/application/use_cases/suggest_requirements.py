"""Use-case: DRAFT screening criteria from a job description to save the human typing (ADR-0022 S4).

This is the assist behind the "اقترح معايير من الوصف" button. It is NOT part of scoring and it
creates NO rubric: it returns text to pre-fill the two criteria boxes, which the human then edits
and approves. Authorship — and therefore INV-8 — stays with the human; the model only drafts.

Free generation, not a grammar: nothing here is scored, so a malformed line is a fail-OPEN the human
simply corrects (or types over) — the opposite of the scoring path, where a cut answer fails CLOSED.
The JD is untrusted (INV-9): it is sanitised and fenced, and the human reviews every drafted line
before any of it becomes a criterion.

Two passes: a focused classify (did the user paste a CV into the JD box?) then, only if it is really
a JD, the extraction. The classify MUST be its own call — folding it into the extraction prompt let
the "extract" framing win and the model extracted from a CV anyway (measured).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from importlib.resources import files

from ghirbal.application.ports.inference import InferenceBackend, InferenceRequest, StopReason
from ghirbal.domain.cv import sanitize_untrusted

logger = logging.getLogger(__name__)


def _asset(name: str) -> str:
    return files("ghirbal").joinpath(f"resources/prompts/{name}").read_text("utf-8")


_JOB_PLACEHOLDER = "{{JOB_TEXT}}"
_INPUT_PLACEHOLDER = "{{INPUT_TEXT}}"
_TEMPLATE = _asset("extract.v1.txt")
_CLASSIFY_TEMPLATE = _asset("classify_input.v1.txt")
_MAX_TOKENS = 1024  # measured: a ~40-line JD drafts ~15 criteria in ~360 tokens; ~2.5x margin
_CLASSIFY_TOKENS = 100  # a one-line reason + the verdict token; measured ~2-6s

# The classify step ends its verdict with this exact underscore token when the text is a CV. The
# underscore form appears ONLY in that verdict line, never in the reasoning prose ("سيرة ذاتية" with
# a space), so a substring test is unambiguous. Stop at the data fence so the model can't ramble.
_CV_MARKER = "سيرة_ذاتية"
_CLASSIFY_STOP = ("<<<",)


@dataclass(frozen=True)
class SuggestedCriteria:
    """Draft text for the two boxes. ``truncated`` when the model was cut off mid-draft, so the UI
    can tell the human the list may be partial. ``not_a_job_description`` when the model judged the
    text to be a CV / résumé / unrelated — a wrong-box mistake, surfaced instead of fabricating
    criteria from it (a user will paste a CV into the JD box; the model tells them, ADR-0022)."""

    must_have_text: str
    nice_to_have_text: str
    truncated: bool
    not_a_job_description: bool = False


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


def _is_cv_not_a_jd(jd_text: str, backend: InferenceBackend) -> bool:
    """A focused, SEPARATE first pass: did the user paste a CV into the job-description box?

    It must be its own call — folding the check into the extraction prompt failed (measured): the
    "extract criteria" framing dominates and the model extracts anyway. Given room to reason in its
    own call, the model reliably tells a person's CV (even a terse one — it spots the name) from a
    role's requirements. Only a CLEAR "this is a CV" verdict refuses; anything unclear proceeds, so
    a genuine JD is never falsely blocked (the human reviews every drafted criterion anyway).
    """
    head, tail = _CLASSIFY_TEMPLATE.split(_INPUT_PLACEHOLDER, 1)
    prompt = head + sanitize_untrusted(jd_text, flatten=False) + tail
    verdict = backend.infer(
        InferenceRequest(
            prompt=prompt, grammar=None, max_tokens=_CLASSIFY_TOKENS, seed=0, stop=_CLASSIFY_STOP
        )
    )
    return _CV_MARKER in verdict.text


def suggest_requirements(jd_text: str, backend: InferenceBackend) -> SuggestedCriteria:
    if _is_cv_not_a_jd(jd_text, backend):
        # Wrong box: never fabricate criteria from a candidate's CV — tell the human (ADR-0022).
        logger.info("event=requirements_suggested not_a_job_description=True")
        return SuggestedCriteria("", "", truncated=False, not_a_job_description=True)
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
