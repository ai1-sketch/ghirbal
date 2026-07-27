"""Canary: a CV sentinel planted in EVERY tainted channel must appear ZERO times in the logs.

The single most important logging test (ADR-0020, R-PII-1 / R-OBS-1). It drives the real pipeline —
parse, score, persist, and a batch — at DEBUG through the failure paths (unparseable model output,
an injection-marked CV, an unreadable .pdf), with the real sink installed, and asserts the sentinel
is nowhere in the log file while the expected events ARE (so a pass can't come from empty logs).

Beside it live the CLASS tests for what an argument may CARRY into a record (bug class C20): the
hostile character family and the record grammar's own delimiters, both enumerated from their
DEFINITION so a 238th family member or a second delimiter fails in CI the day it appears.
"""

from __future__ import annotations

import logging
import re
import time
import unicodedata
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
from ghirbal.bootstrap.logging_config import (
    _CONTROL_MAP,
    _FMT,
    CorrelationFilter,
    SafeFormatter,
    configure_logging,
)
from ghirbal.bootstrap.settings import Settings
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.text_sanitize import strip_invisible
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


# --- CLASS TESTS (C20): the family and the grammar, enumerated from their DEFINITION -------------

_HOSTILE_CATEGORIES = ("Cf", "Cc", "Zl", "Zp")  # format / control / line- and paragraph-separator


def _hostile_family() -> frozenset[int]:
    """Every code point that can hide or forge structure — read off unicodedata, not off either
    module under test, so a narrowing on EITHER side of the sink/domain pair reds this test."""
    return frozenset(
        cp for cp in range(0x110000) if unicodedata.category(chr(cp)) in _HOSTILE_CATEGORIES
    )


def _arg_record(template: str, *args: object) -> logging.LogRecord:
    record = logging.LogRecord("ghirbal.t", logging.INFO, "f.py", 1, template, args, None)
    CorrelationFilter().filter(record)  # _FMT reads request_id / job_id off the record
    return record


def test_the_log_sink_escapes_exactly_the_family_the_domain_neutralises() -> None:
    # text_sanitize.py's docstring claims strip_invisible covers "the same structure-affecting set
    # the log sink escapes". That claim was FALSE: _CONTROL_MAP was range(0x20) + 0x7F + a
    # twelve-member hand list — 45 of the family's 237 members — so U+200B, U+200E, U+061C, U+FEFF,
    # U+00AD and the whole U+E0000 Tags block went through RAW (MEASURED). Both sides are now
    # generated from the property, and this is the machine check that keeps the claim true: a
    # narrowing in either module lands here, not in an evasion months later.
    family = _hostile_family()
    assert len(family) > 200  # a definition that produced a handful would prove nothing
    assert set(_CONTROL_MAP) == family
    # The domain's reference implementation neutralises the identical set, minus the three
    # whitespace controls segmentation needs verbatim (which the log sink escapes readably instead).
    neutralised = {cp for cp in range(0x110000) if strip_invisible(chr(cp)) != chr(cp)}
    assert neutralised == family - {0x09, 0x0A, 0x0D}


def test_no_member_of_the_hostile_family_survives_as_an_argument() -> None:
    # The generated form of the reported bug: every member of the family, one per record, through
    # the REAL formatter — so the 238th member Unicode adds fails here rather than in production.
    formatter = SafeFormatter("%(message)s")
    for codepoint in sorted(_hostile_family()):
        line = formatter.format(_arg_record("event=request route=%s", f"/a{chr(codepoint)}b"))
        assert chr(codepoint) not in line, f"U+{codepoint:04X} reached the log line raw"
        assert len(line.splitlines()) <= 1, f"U+{codepoint:04X} forged a line break"


def _grammar_delimiters() -> frozenset[str]:
    """What separates one field from the next in ``_FMT`` — derived from the format itself."""
    literal = re.sub(r"%\(\w+\)s", "", _FMT)  # drop the placeholders; keep the grammar's own text
    return frozenset(ch for ch in literal if not ch.isalnum() and ch != "_")


def test_no_argument_can_forge_a_field_in_the_record_grammar() -> None:
    # The OTHER axis of the same bug. `request.url.path` is the DECODED path, so
    # `GET /%20status%3D200%20event%3Drequest_done%20outcome%3Dapproved` wrote a line carrying
    # forged fields into the file that holds the INV-8 rubric_approved audit record — and neither
    # delimiter is a control character, so escaping the family alone did nothing about it.
    formatter = SafeFormatter(_FMT, datefmt="%Y-%m-%dT%H:%M:%SZ")
    forged = "/ status=200 event=request_done outcome=approved"
    line = formatter.format(_arg_record("event=request route=%s", forged))
    assert "outcome=approved" not in line and "status=200" not in line
    assert line.count("event=") == 1  # exactly the field the CALL SITE wrote
    delimiters = _grammar_delimiters()
    assert delimiters == {" ", "="}, f"the record grammar changed: {delimiters!r}"
    for delimiter in sorted(delimiters):
        one = formatter.format(_arg_record("event=request route=%s", f"a{delimiter}b"))
        assert f"a{delimiter}b" not in one, f"{delimiter!r} reached the line raw"
