"""Canary: a CV sentinel planted in EVERY tainted channel must appear ZERO times in the logs.

The single most important logging test (ADR-0020, R-PII-1 / R-OBS-1). It drives the real pipeline —
parse, score, persist, and a batch — at DEBUG through the failure paths (unparseable model output,
an injection-marked CV, an unreadable .pdf), with the real sink installed, and asserts the sentinel
is nowhere in the log file while the expected events ARE (so a pass can't come from empty logs).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from ghirbal.adapters.outbound.parsing.registry import RegistryDocumentParser
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import InMemoryScorecardRepository
from ghirbal.application.ports.inference import InferenceRequest, InferenceResult, StopReason
from ghirbal.application.use_cases.analyze_and_store import analyze_and_store
from ghirbal.application.use_cases.analyze_cv import AnalyzeCvRequest
from ghirbal.application.use_cases.batch_runner import BatchJobRunner
from ghirbal.application.use_cases.batch_score import AnalysisPorts, BatchCv
from ghirbal.bootstrap.logging_config import configure_logging
from ghirbal.bootstrap.settings import Settings
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import RequirementCategory, RequirementId, RubricVersion

SENTINEL = "Zx9CANARYcv7Qw"  # a CV sentinel; must never reach a log line


class _SentinelBackend:
    """Returns the sentinel as its output (invalid JSON) — exercises the unparseable path too."""

    def infer(self, request: InferenceRequest) -> InferenceResult:
        _ = request
        # COMPLETE so this exercises the UNPARSEABLE path (the sentinel is not JSON) rather than the
        # new incomplete-generation path — the canary is about content never reaching a log.
        return InferenceResult(
            text=SENTINEL,
            model_id="fake",
            model_sha256="0" * 64,
            stop_reason=StopReason.COMPLETE,
        )

    def health(self) -> bool:
        return True


@pytest.fixture
def _isolate_root_logging() -> Iterator[None]:
    root = logging.getLogger()
    saved, level, raises = root.handlers[:], root.level, logging.raiseExceptions
    try:
        yield
    finally:
        root.handlers[:] = saved
        root.setLevel(level)
        logging.raiseExceptions = raises


def _wait_terminal(runner: BatchJobRunner, job_id: str) -> None:
    for _ in range(250):
        snapshot = runner.get(job_id)
        if snapshot is not None and snapshot.status != "running":
            return
        time.sleep(0.02)
    raise AssertionError("batch did not finish in time")


def test_no_cv_content_reaches_the_logs(tmp_path: Path, _isolate_root_logging: None) -> None:
    configure_logging(Settings(data_dir=tmp_path, log_level="DEBUG"))
    parser = RegistryDocumentParser({".txt": TextDocumentParser(), ".md": TextDocumentParser()})
    backend = _SentinelBackend()
    repo = InMemoryScorecardRepository()
    rubric = Rubric(
        (Requirement(RequirementId("R1"), "python", RequirementCategory.MUST_HAVE),),
        RubricVersion("v1"),
        approved=True,
    )
    body = f"{SENTINEL} >>>>> injected".encode()  # sentinel + a fence -> injection_suspected path

    # single analyze: sentinel in the body, the filename, and the cv_id
    analyze_and_store(
        AnalyzeCvRequest(f"{SENTINEL}#0", body, f"{SENTINEL}.txt", rubric), parser, backend, repo
    )
    # batch through the runner: a good .txt + an unreadable .pdf (start/finish + item_unreadable)
    runner = BatchJobRunner(AnalysisPorts(parser, backend, repo))
    cvs = (
        BatchCv(f"{SENTINEL}#1", f"{SENTINEL}.txt", body),
        BatchCv(f"{SENTINEL}#2", f"{SENTINEL}.pdf", body),
    )
    _wait_terminal(runner, runner.start(cvs, rubric))

    for handler in logging.getLogger().handlers:
        handler.flush()
    log_text = (tmp_path / "logs" / "ghirbal.log").read_text(encoding="utf-8")

    assert SENTINEL not in log_text  # THE proof — no CV content, filename, cv_id, or model output
    # ...and logging actually ran across the paths (a pass must not come from empty logs):
    for event in (
        "event=scored",
        "event=needs_review",
        "event=model_output_unparseable",
        "event=batch_start",
        "event=batch_finish",
        "event=batch_item_unreadable",
    ):
        assert event in log_text, f"missing {event}"
