"""The real entailment checker: mDeBERTa-v3-xnli on CPU, via ONNX Runtime (ADR-0027).

R-ARCH-1: ``onnxruntime`` and ``tokenizers`` appear ONLY in this file. Everything model-specific --
the hypothesis template, the decision threshold, the refusal to judge quantities -- is knowledge
about THIS model, so it lives here and not in the use-case. The port stays a plain question.

Every number below was measured on a Gulf-CV set (Arabic + English + cross-lingual), not taken from
a model card; see ADR-0027 for the table and `tests/contract/test_entailment_onnx.py` for the guard.
"""
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false, reportMissingParameterType=false
# ^ onnxruntime (a C++ binding) ships no type stubs; its use is confined to this adapter.

from __future__ import annotations

import logging
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import cast

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from ghirbal.application.ports.entailment import (
    Entailment,
    EntailmentRequest,
    EntailmentResult,
)
from ghirbal.domain.untrusted_text import matching_variants

logger = logging.getLogger(__name__)

# The model's own label order (config.json id2label): 0=entailment, 1=neutral, 2=contradiction.
_ENTAILMENT = 0
_MAX_TOKENS = 512  # the checkpoint's max_position_embeddings — longer input is truncated, not split

# Measured on the Gulf-CV set, fp32: gold-supported claims sit at median P(entailment) 0.97, while
# ungrounded ones sit at median 0.006 with p90 0.054 — the two are decisively separated, so the
# threshold sits in the empty middle. 0.10 catches 93% of ungrounded claims for an 8% false-review
# rate; raising it buys ~4% more at double the false reviews. Below LOW we dare say "not entailed";
# above HIGH we say "entailed"; the gap is UNKNOWN, which claims nothing either way (INV-4).
_LOW = 0.10
_HIGH = 0.50
# NOTE: _HIGH is inert downstream today — the sole consumer (grounding) acts only on
# NOT_ENTAILED/ERROR, so ENTAILED (>= _HIGH) vs UNKNOWN (the middle gap) flips no verdict. The split
# is kept for the ADR-0027 tri-state's honesty, not a behavioral effect; re-tuning _HIGH alone moves
# nothing until a consumer reads ENTAILED.

# NLI is documented-weak on quantities (EQUATE: no gain over a majority baseline), and we
# measured it: "eight years" vs "5 years required" reads as CONTRADICTION. A rubric line asking
# for a DURATION is therefore UNKNOWN, not a guess -- the comparison stays in code, exact.
#
# Key on the time UNIT, never a bare digit: a digit spells the amount in only one rubric form
# ("5 years") and MIS-fires elsewhere -- a bare `\d` also matched cert codes / versions
# ("ISO 27001", "Java 17") and silently DISABLED grounding for every numbered certification, a
# real loss of the ADR-0027 defense (NLI handles those fine). The unit alternation covers digit
# and word, EN and AR, including accusative/dual forms ("عاماً", "عامان") -- check() normalizes
# the hypothesis (harakat stripped) first so those reach it. The hypothesis is the HUMAN's rubric
# (only the premise is untrusted), so this cannot be dodged from a CV.
#
# KNOWN LIMIT (bounded, tracked in ADR-0027): عام and أشهر are polysemous ("year"/"general",
# "months"/"most famous"), so a title like "مدير عام" over-SKIPS grounding. That only disables a
# supplementary check on that line, never a verdict or number (INV-4); and أشهر is genuinely
# ambiguous without harakat, so a wordlist cannot fix it -- the real fix is a number-adjacency
# redesign, deferred to its own measured change rather than risk a fairness regression.
_QUANTITY = re.compile(
    r"\b(?:years?|months?"
    r"|سنة|سنوات|سنين|سنتين|سنتان"
    r"|عام|عاما|عامين|عامان|أعوام"
    r"|شهر|شهرا|شهرين|شهران|شهور|أشهر)\b",
    re.IGNORECASE,
)


def _is_duration(hypothesis: str) -> bool:
    """True if the rubric line asks for a time DURATION, which NLI cannot compare (see _QUANTITY).

    Matched over EVERY normalised spelling the injection detector uses, not over a bare decoration
    strip. This guard is the SECOND consumer of that shared normalisation and it was left on the
    old one-strip call, so the identical boundary destruction that blinded the detector disabled
    this abstention and it FAILED OPEN — NLI was handed the duration question this adapter's own
    docstring says it cannot answer. No attacker is needed: the hypothesis is the human's rubric
    line, and kashida elongation is simply what justified Arabic Word text contains ("5 سنـوات"),
    as is a presentation form out of a PDF-pasted JD (audit C07).

    An unscannable spelling (``None``, INV-9) is skipped rather than treated as a duration: that is
    the direction that ADDS a check, because grounding can only ever ADD a review. Abstaining on it
    would silently drop the ADR-0027 defence for that line (INV-4).
    """
    readings = matching_variants(hypothesis)
    return any(_QUANTITY.search(v) is not None for v in readings if v is not None)


@lru_cache(maxsize=4096)
def _is_arabic_letter(char: str) -> bool:
    """A LETTER of the Arabic script, by predicate — never a literal range (audit C45).

    The range this replaced, ``[؀-ۿ]``, was wrong in both directions: it held 103 NON-letters, so a
    single Arabic comma or Arabic-Indic digit in a bilingual Gulf rubric line ("AWS certification,
    PMP، ITIL") picked the Arabic frame for English text — quietly penalising exactly the
    applicants this frame exists to serve, per ``_as_hypothesis`` below; and it stopped at U+06FF,
    so Arabic Supplement, Extended-A and the presentation forms a PDF-pasted JD carries were read
    as non-Arabic. Category + name is the definition itself, and a future Unicode block is covered
    on the day it is added. Cached: a rubric line is short and the same letters repeat.
    """
    return unicodedata.category(char) in ("Lo", "Lm") and "ARABIC" in unicodedata.name(char, "")


def _softmax(logits: np.ndarray) -> np.ndarray:
    shifted = logits - float(np.max(logits))
    exponentiated = np.exp(shifted)
    return exponentiated / float(np.sum(exponentiated))


def _as_hypothesis(requirement: str) -> str:
    """A requirement is a noun phrase ("AWS certification"); XNLI wants a claim about someone.

    Measured: the bare phrase scores 88.1% and the templated claim 89.8%, but the real gain is
    separation -- ungrounded claims drop from p90 0.32 to p90 0.05, which is what a threshold
    needs. Arabic requirements get an Arabic frame; an English frame around Arabic text scores
    worse and is the kind of thing that quietly penalises the applicants we exist to serve.
    """
    if any(_is_arabic_letter(char) for char in requirement):
        return f"المرشح لديه {requirement}."
    return f"The candidate has {requirement}."


class OnnxEntailmentChecker:
    """Local NLI over ONNX Runtime. Loads the model once; `check` is a pure forward pass."""

    def __init__(self, model_path: Path, tokenizer_path: Path, *, threads: int = 4) -> None:
        # INV-1, egress channel 2: the Windows onnxruntime wheels ship ETW/telemetry ON by default.
        # It is NATIVE (not a Python socket), so block_network can't see it and the CPU pin below
        # doesn't touch it. The switch is a MODULE-level global (not a SessionOptions method), so it
        # turns telemetry off for all onnxruntime use in the process — which is only this adapter.
        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        # INV-1, egress channel 1: pin the CPU provider. With providers=None onnxruntime picks
        # WHATEVER execution provider is installed (a GPU/remote one could route a CV off-device).
        # Naming the list keeps a CV on this machine; never fall back to the installed default.
        self._session = ort.InferenceSession(
            str(model_path), options, providers=["CPUExecutionProvider"]
        )
        self._input_names = {i.name for i in self._session.get_inputs()}
        self._tokenizer = Tokenizer.from_file(str(tokenizer_path))
        # only_first, NOT the default longest_first: truncate ONLY the premise (the untrusted CV
        # evidence), never the hypothesis (the human's rubric claim). longest_first would silently
        # clip a long claim to a partial one the premise trivially entails — a false "grounded". The
        # fail-safe is STRUCTURAL, not a monotonicity claim about NLI: grounding only ever ADDS a
        # review (NOT_ENTAILED/ERROR fire; ENTAILED/UNKNOWN are no-ops), so no truncation outcome
        # can remove a review that would otherwise fire. A pathological >512-token hypothesis can't
        # be truncated here, so encode() (below, inside the try) raises -> ERROR, never a verdict on
        # a partial claim; the error signal makes the claiming requirement reach review.
        self._tokenizer.enable_truncation(max_length=_MAX_TOKENS, strategy="only_first")

    def check(self, request: EntailmentRequest) -> EntailmentResult:
        if _is_duration(request.hypothesis):
            return EntailmentResult(Entailment.UNKNOWN)
        try:
            probabilities = self._probabilities(request)
        except Exception as exc:  # noqa: BLE001 — a checker fault must not fail a scoring run
            # The TYPE only, deliberately: `logger.exception` would attach the traceback, and a
            # tokenizer that echoes its input in the message would put CV text in the log
            # (R-PII-1). ERROR leaves the claim unanswered and explicitly routes it to review;
            # unlike a deliberate UNKNOWN abstention, backend failure cannot silently pass.
            logger.error("event=entailment_failed error=%s", type(exc).__name__)
            return EntailmentResult(Entailment.ERROR)
        entailment = float(probabilities[_ENTAILMENT])
        if entailment < _LOW:
            return EntailmentResult(Entailment.NOT_ENTAILED, confidence=1.0 - entailment)
        if entailment >= _HIGH:
            return EntailmentResult(Entailment.ENTAILED, confidence=entailment)
        return EntailmentResult(Entailment.UNKNOWN, confidence=entailment)

    def _probabilities(self, request: EntailmentRequest) -> np.ndarray:
        encoded = self._tokenizer.encode(request.premise, _as_hypothesis(request.hypothesis))
        feed = {
            "input_ids": np.array([encoded.ids], dtype=np.int64),
            "attention_mask": np.array([encoded.attention_mask], dtype=np.int64),
        }
        if "token_type_ids" in self._input_names:
            feed["token_type_ids"] = np.array([encoded.type_ids], dtype=np.int64)
        # run() is typed as possibly returning SparseTensor; this graph's single output is a dense
        # [1, 3] logit array (entailment/neutral/contradiction) — cast, as the PDF adapter does.
        logits = cast(np.ndarray, self._session.run(None, feed)[0])
        return _softmax(logits[0])
