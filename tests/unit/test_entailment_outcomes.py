"""The ONNX adapter distinguishes deliberate abstention from execution failure (GHIRBAL-008)."""

from __future__ import annotations

import numpy as np
import pytest

from ghirbal.adapters.outbound.entailment.onnx import OnnxEntailmentChecker
from ghirbal.application.ports.entailment import Entailment, EntailmentRequest

_REQUEST = EntailmentRequest("AWS Certified Solutions Architect", "AWS certification")


class _FailingChecker(OnnxEntailmentChecker):
    def __init__(self) -> None:
        pass

    def _probabilities(self, request: EntailmentRequest) -> np.ndarray:
        _ = request
        raise RuntimeError("broken test session")


class _LowConfidenceChecker(OnnxEntailmentChecker):
    def __init__(self) -> None:
        pass

    def _probabilities(self, request: EntailmentRequest) -> np.ndarray:
        _ = request
        return np.array([0.2, 0.4, 0.4], dtype=np.float32)


def test_runtime_failure_is_error_not_unknown() -> None:
    result = _FailingChecker().check(_REQUEST)
    assert result.verdict is Entailment.ERROR


def test_low_confidence_gap_remains_unknown() -> None:
    result = _LowConfidenceChecker().check(_REQUEST)
    assert result.verdict is Entailment.UNKNOWN
    assert result.confidence == pytest.approx(0.2)


def test_duration_decline_remains_unknown_even_if_forward_pass_would_fail() -> None:
    request = EntailmentRequest("Eight years of Python", "5 years of Python")
    assert _FailingChecker().check(request).verdict is Entailment.UNKNOWN
