"""INV-1 for the ONNX entailment adapter, verified WITHOUT the 1.1 GB model, on every CI run.

test_entailment_onnx.py asserts get_providers() == ["CPUExecutionProvider"] against the RUNTIME, but
that whole file is ``-m entailment`` (skipped in CI unless the model is provisioned). This unit test
pins the two construction-time INV-1 choices the adapter makes on every CI run — that it ASKS for
CPU-only and disables telemetry. It pins intent, not the runtime honoring it (that stays the
model-gated get_providers() check): both together are the guarantee.

Two egress channels the adapter must close:
- providers=["CPUExecutionProvider"] — with providers=None onnxruntime auto-picks any installed EP.
- disable_telemetry_events() — the Windows wheels enable native ETW telemetry by default, which
  block_network (Python-socket only) cannot observe.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import ghirbal.adapters.outbound.entailment.onnx as onnx_mod
from ghirbal.adapters.outbound.entailment.onnx import OnnxEntailmentChecker


def test_onnx_checker_pins_cpu_and_disables_telemetry_without_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {"telemetry_disabled": False}

    def _fake_disable_telemetry() -> None:
        captured["telemetry_disabled"] = True

    class _FakeSession:
        def __init__(self, _model_path: str, _options: Any, providers: list[str]) -> None:
            captured["providers"] = providers

        def get_inputs(self) -> list[Any]:
            return []

    class _FakeTokenizer:
        @classmethod
        def from_file(cls, _path: str) -> _FakeTokenizer:
            return cls()

        def enable_truncation(self, **_kwargs: Any) -> None:
            pass

    # Patch the NAMES the adapter uses (not the Rust/native classes), so construction runs with no
    # model or tokenizer file. The real SessionOptions is cheap + in-process, so it's left alone;
    # only the egress switches are captured. The assertions below are the INV-1 guarantee.
    monkeypatch.setattr(onnx_mod.ort, "disable_telemetry_events", _fake_disable_telemetry)
    monkeypatch.setattr(onnx_mod.ort, "InferenceSession", _FakeSession)
    monkeypatch.setattr(onnx_mod, "Tokenizer", _FakeTokenizer)

    OnnxEntailmentChecker(Path("model.onnx"), Path("tokenizer.json"))

    assert captured["providers"] == ["CPUExecutionProvider"]  # CPU only, not the installed default
    assert captured["telemetry_disabled"] is True  # no native ETW phone-home
