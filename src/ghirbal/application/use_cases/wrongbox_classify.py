"""Shared machinery for the two wrong-box classifiers (ADR-0023).

Both ask a binary question and, after one free reasoning line, emit an ABSTRACT verdict token
(خيار_أ / خيار_ب) with no meaning the reasoning would echo. Measured: MEANINGFUL markers fail two
ways — the model echoes a marker word already in its reasoning, and after the correct one it lists
the other type's word too ("both-markers ramble") — so a substring/last-line parse picks wrong.
Abstract markers remove both: the model just repeats its ONE chosen opaque token.

Read by a STRICT TRI-STATE parser (Codex review): a marker counts only as a standalone line; the
generation MUST be COMPLETE; exactly one distinct marker wins; both, none, or a malformed / cut /
looping generation is UNKNOWN. UNKNOWN fails OPEN — the caller proceeds, no warning — and never
masquerades as "the box is correct". Convention shared by both classifiers:
    خيار_أ = the box's EXPECTED content (proceed, no warning)
    خيار_ب = the WRONG-BOX thing to warn about
so a caller only asks: did we get خيار_ب?

Security posture (red-team F2/F4): the verdict is model-generated free text over an UNTRUSTED paste,
and this model has no injection guardrail — a crafted paste can force or suppress the verdict, and a
padded paste can exhaust the token budget to UNKNOWN. This is a best-effort, NON-BLOCKING assist: it
never blocks (INV-8), never feeds scoring, cannot mint a rubric (INV-9), and its flag must NEVER be
escalated into an action (auto-reject / hide / filter). A clean-set accuracy number is a quality
signal, not an adversarial guarantee.
"""

from __future__ import annotations

import logging
import unicodedata

from ghirbal.application.ports.inference import (
    InferenceBackend,
    InferenceRequest,
    StopReason,
)
from ghirbal.domain.errors import GhirbalError
from ghirbal.domain.untrusted_text import strip_invisible

logger = logging.getLogger(__name__)

EXPECTED = unicodedata.normalize("NFC", "خيار_أ")  # the box's expected content — proceed
WRONG_BOX = unicodedata.normalize("NFC", "خيار_ب")  # the misplaced document/CV — warn
_MARKERS = (EXPECTED, WRONG_BOX)

# How much of the untrusted paste each caller samples for its classify prompt: a document's TYPE is
# obvious in the first lines, and this keeps the prompt in-context. ONE home for the budget both
# wrong-box callers slice to (F195/F211), so re-tuning it after a measurement can't silently diverge
# the two passes on the same pasted document.
WRONGBOX_SAMPLE_CHARS = 2000

_STOP = ("<<<", ">>>")  # never let the model echo a data fence into its answer
# A one-line reason + the marker; generous so a clean answer never hits the ceiling (=> TRUNCATED).
_MAX_TOKENS = 160
# Trailing decoration the model may wrap a standalone marker line in; trimmed before matching so a
# marker with punctuation ("خيار_ب.") or markdown emphasis ("**خيار_ب**") still counts, while a
# marker inside a sentence does not. Includes `*`/backtick: the marker neither starts nor ends with
# them, so a small model bolding its final answer (a common habit) can't collapse the guard (F214).
_TRIM = " \t.:،؛؟!)(\"'«»…-*`"


def _standalone_markers(text: str) -> set[str]:
    """The set of verdict tokens that appear as a line of their OWN (not inside a sentence).

    The model's output is normalised the same way the untrusted INPUT already is (red-team F1): a
    small Arabic model routinely wraps a line whose token holds a Latin-adjacent "_" in bidi/format
    marks (RLM/LRM/ALM, category Cf) or trailing Arabic punctuation, which would otherwise make a
    correct "خيار_ب" not equal the marker and silently collapse the guard to UNKNOWN. NFC +
    strip_invisible + a wide trim make the match robust.
    """
    found: set[str] = set()
    for line in text.splitlines():
        token = unicodedata.normalize("NFC", strip_invisible(line)).strip().strip(_TRIM).strip()
        if token in _MARKERS:
            found.add(token)
    return found


def parse_verdict(text: str, stop_reason: StopReason) -> str | None:
    """The one marker the model committed to, or None (UNKNOWN).

    None unless we are sure: a non-COMPLETE generation, no standalone marker, or BOTH markers (a
    self-contradictory output — we do NOT pick the first; that would launder a contradiction into a
    confident answer). None fails open upstream.
    """
    if stop_reason is not StopReason.COMPLETE:
        return None
    found = _standalone_markers(text)
    return next(iter(found)) if len(found) == 1 else None


def looks_like_wrong_box(prompt: str, backend: InferenceBackend) -> bool:
    """Run ONE cache-free, seeded classify pass; True only on a confident WRONG_BOX verdict.

    cache_prompt=False so the verdict is a function of the INPUT alone, not request history (INV-6,
    ADR-0023 F6). Any backend error, or an UNKNOWN/EXPECTED verdict, returns False — best-effort,
    never blocks (the human still reviews on screen).
    """
    try:
        result = backend.infer(
            InferenceRequest(
                prompt=prompt,
                grammar=None,
                max_tokens=_MAX_TOKENS,
                seed=0,
                stop=_STOP,
                cache_prompt=False,
            )
        )
    except GhirbalError as exc:
        # Fail-open (the human still reviews on screen) but NEVER silent: a swallowed backend error
        # means a wizard assist quietly did not run, and the operator must be able to grep it
        # (R-CODE-3, ADR-0020). PII-safe — the exc TYPE only, never str(exc) (R-PII-1).
        logger.warning("event=wrongbox_backend_failed exc_type=%s", type(exc).__name__)
        return False
    verdict = parse_verdict(result.text, result.stop_reason)
    logger.info(
        "event=wrongbox_classified verdict=%s complete=%s",
        verdict or "unknown",
        result.stop_reason is StopReason.COMPLETE,
    )
    return verdict == WRONG_BOX
