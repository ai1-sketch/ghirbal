"""Fail if any log call could carry CV/rubric/model content (R-PII-1 / R-OBS-1, ADR-0020).

Defense-in-depth over the structural sink (``logging_config.SafeFormatter`` / ``NamespaceFilter``).
Two AST checks over ``src/ghirbal``:

1. A log message must be a plain literal with lazy ``%``-args — never an f-string, ``str.format()``,
   or a computed ``BinOp`` (concatenation / pre-``%``-format), all of which interpolate a value into
   the message at the call site (also the R-OBS-1 lazy-formatting rule).
2. No log-call argument may reference a taint-denylisted identifier (CV text/bytes, prompt, grammar,
   model output, evidence quotes, DB payload, filename, cv_id, error string, or a captured child-log
   ring). Derive a safe scalar (``ext``, ``size``, ``*_len``, an id) OUTSIDE the call and log that.
3. A bare exception object — or ``str(exc)`` / ``repr(exc)`` — as a POSITIONAL arg is refused: the
   sink strips only ``exc_info=`` / ``logger.exception(...)``, NOT a ``%``-arg, so the exception
   message (which can carry third-party/model text) survives. Log ``type(exc).__name__``.

The directory is resolved relative to this file (never the CWD).
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src" / "ghirbal"

_LOG_METHODS = frozenset(
    {"debug", "info", "warning", "warn", "error", "exception", "critical", "fatal", "log"}
)
_LOG_RECEIVERS = {"logger", "log", "_logger", "LOGGER", "_log"}
_DENYLIST = {
    "text",
    "prompt",
    "grammar",
    "content",
    "blocks",
    "blocks_by_id",
    "quotes",
    "quote",
    "payload",
    "data",
    "raw",
    "filename",
    "cv_id",
    "cv_text",
    "body",
    "error",
    "_recent_output",  # the model-server captured-child-output ring (R-PII-1)
    "_output",
    # Content-bearing STRING names in the grounding path — the CV premise + the rubric hypothesis
    # are raw text SafeFormatter does NOT strip as a %-arg (it strips exception messages + caps the
    # line, not arbitrary args). Named so a future `logger.info("x=%s", premise)` fails the gate
    # loudly instead of leaking (re-audit: the sink's guarantee is level-based, not arg-based). Kept
    # to raw-content-only names: model text is `notes.text`/`result.text` (caught by "text");
    # "jd_context"/"notes" are NOT listed — they appear in safe transforms (`bool(jd_context)`,
    # `notes.stop_reason.value`) the coarse name-match would false-flag.
    "premise",
    "hypothesis",
    "evidence_quotes",  # the applicant's own cited words (a ScoredRequirement attr) — R-PII-1
}
# Bare exception names whose str() carries a message the sink does NOT strip as a positional arg.
_EXC_NAMES = {"exc", "err", "exception", "ex"}


def _receiver_is_logger(recv: ast.expr) -> bool:
    if isinstance(recv, ast.Name):
        return recv.id in _LOG_RECEIVERS
    if isinstance(recv, ast.Attribute):
        return recv.attr in _LOG_RECEIVERS
    if isinstance(recv, ast.Call):  # logging.getLogger(__name__).info(...)
        return isinstance(recv.func, ast.Attribute) and recv.func.attr == "getLogger"
    return False


def _message_offense(msg: ast.expr) -> str | None:
    if isinstance(msg, ast.JoinedStr):
        return "log message is an f-string (use a literal + lazy %-args)"
    if isinstance(msg, ast.BinOp):
        return "log message is computed (concat/%-format; use a literal + lazy %-args)"
    if (
        isinstance(msg, ast.Call)
        and isinstance(msg.func, ast.Attribute)
        and msg.func.attr == "format"
    ):
        return "log message uses .format() (use a literal + lazy %-args)"
    return None


def _exception_arg_offense(arg: ast.expr) -> str | None:
    """Flag a bare exception, or str()/repr() of anything, used as a positional log arg.

    The check is on the TOP-LEVEL arg node, so the safe extractor ``type(exc).__name__`` (an
    Attribute, not a bare Name or a str/repr call) is deliberately NOT flagged.
    """
    if isinstance(arg, ast.Name) and arg.id in _EXC_NAMES:
        return f"bare exception '{arg.id}' as a log arg leaks its message; use type(exc).__name__"
    if (
        isinstance(arg, ast.Call)
        and isinstance(arg.func, ast.Name)
        and arg.func.id in ("str", "repr")
    ):
        return f"{arg.func.id}(...) as a log arg stringifies into the message; derive a safe scalar"
    return None


def _tainted_names(args: list[ast.expr]) -> list[str]:
    hits: list[str] = []
    for arg in args:
        for sub in ast.walk(arg):
            name = None
            if isinstance(sub, ast.Name):
                name = sub.id
            elif isinstance(sub, ast.Attribute):
                name = sub.attr
            if name in _DENYLIST:
                hits.append(name)
    return hits


def scan_source(text: str, path: str) -> list[str]:
    offenders: list[str] = []
    for node in ast.walk(ast.parse(text)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr not in _LOG_METHODS or not _receiver_is_logger(node.func.value):
            continue
        loc = f"{path}:{node.lineno}"
        msg_index = 1 if node.func.attr == "log" else 0
        if len(node.args) > msg_index:
            offense = _message_offense(node.args[msg_index])
            if offense is not None:
                offenders.append(f"{loc}: {offense}")
        offenders.extend(  # the %-args AFTER the message (exc_info=/stack_info= are kwargs, exempt)
            f"{loc}: {off}"
            for arg in node.args[msg_index + 1 :]
            if (off := _exception_arg_offense(arg)) is not None
        )
        values = [*node.args, *(kw.value for kw in node.keywords)]
        offenders.extend(
            f"{loc}: log arg references tainted '{name}' (R-PII-1)"
            for name in _tainted_names(values)
        )
    return offenders


def main() -> int:
    print(f"scanning for CV-in-log risks: {SRC}")
    offenders: list[str] = []
    scanned = 0
    for path in sorted(SRC.rglob("*.py")):
        scanned += 1
        try:
            offenders.extend(scan_source(path.read_text(encoding="utf-8"), str(path)))
        except (OSError, SyntaxError) as exc:  # unreadable/unparseable source fails closed
            offenders.append(f"{path}: cannot parse ({type(exc).__name__}) — fail closed")
    if scanned == 0:
        print(f"{SRC} not found or holds no .py — did it move?")
        return 1
    for offender in offenders:
        print(offender)
    if offenders:
        print(
            f"\nR-PII-1: {len(offenders)} log-safety issue(s) — no CV/rubric/model content in logs."
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
