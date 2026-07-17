"""Wrong-box classifier-quality eval against a REAL model (ADR-0023).

Opt-in: `pytest -m classifier`, skipped unless GHIRBAL_INFERENCE_URL points at a llama-server. It
exercises the SHIPPING code paths (criteria box: ``criteria_look_like_document``; JD box:
``suggest_requirements(...).not_a_job_description``) so a prompt/parser regression fails here.

The committed cases (``cases.json``) are SYNTHETIC + bilingual (PII-free — R-TEST-3).
To evaluate real data WITHOUT committing it, point GHIRBAL_CLASSIFIER_SET at a JSON list of
``{"text": str, "box": "criteria"|"jd", "label": "wrong"|"right"}`` — added to the run.

Thresholds are per-category (>= 0.9), below 100% so a rare model flip is tolerated but a
real regression still fails. A clean-set number is a quality signal, not an adversarial guarantee.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from ghirbal.adapters.outbound.inference.llamacpp import LlamaCppBackend
from ghirbal.application.ports.inference import InferenceBackend
from ghirbal.application.use_cases.classify_criteria import criteria_look_like_document
from ghirbal.application.use_cases.suggest_requirements import suggest_requirements

# box: which classifier. label: "wrong" = a document/CV that SHOULD flag; "right" = expected
_COMMITTED = Path(__file__).with_name("cases.json")


def _backend() -> InferenceBackend:
    url = os.environ.get("GHIRBAL_INFERENCE_URL", "")
    if not url:
        pytest.skip("set GHIRBAL_INFERENCE_URL to a running llama-server for the classifier eval")
    return LlamaCppBackend(
        url,
        os.environ.get("GHIRBAL_INFERENCE_MODEL_ID", "gemma-4-e2b"),
        os.environ.get("GHIRBAL_INFERENCE_MODEL_SHA256", "0" * 64),
    )


def _cases() -> list[dict[str, str]]:
    cases: list[dict[str, str]] = json.loads(_COMMITTED.read_text("utf-8"))
    external = os.environ.get("GHIRBAL_CLASSIFIER_SET", "")
    if external:
        cases += json.loads(Path(external).read_text("utf-8"))
    return cases


def _flagged(case: dict[str, str], backend: InferenceBackend) -> bool:
    if case["box"] == "criteria":
        return criteria_look_like_document(case["text"], "", backend)
    return suggest_requirements(case["text"], backend).not_a_job_description


@pytest.mark.classifier
def test_wrong_box_classifier_quality() -> None:
    backend = _backend()
    tally: dict[tuple[str, str], list[int]] = {}  # (box, label) -> [correct, total]
    for case in _cases():
        flagged = _flagged(case, backend)
        correct = flagged if case["label"] == "wrong" else not flagged
        acc = tally.setdefault((case["box"], case["label"]), [0, 0])
        acc[0] += int(correct)
        acc[1] += 1

    report = {f"{box}:{label}": f"{c}/{t}" for (box, label), (c, t) in tally.items()}
    print("classifier quality:", report)
    for (box, label), (correct, total) in tally.items():
        assert correct / total >= 0.9, f"{box}:{label} {correct}/{total} below 0.9 — {report}"
