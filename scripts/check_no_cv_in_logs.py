"""Fail if any log call could carry CV/rubric/model content (R-PII-1 / R-OBS-1, ADR-0020).

Defense-in-depth over the structural sink (``logging_config.SafeFormatter`` / ``NamespaceFilter``).
Three AST checks over ``src/ghirbal``:

1. A log message must be a plain literal with lazy ``%``-args — never an f-string, ``str.format()``,
   or a computed ``BinOp`` (concatenation / pre-``%``-format), all of which interpolate a value into
   the message at the call site (also the R-OBS-1 lazy-formatting rule).
2. No log-call argument may reference a taint-denylisted identifier (CV text/bytes, prompt, grammar,
   model output, evidence quotes, DB payload, filename, cv_id, error string, or a captured child-log
   ring). Taint propagates through one or more direct aliases in the same module/function scope, but
   not through reductions or derivations. Derive a safe scalar (``ext``, ``size``, ``*_len``, an id)
   OUTSIDE the call and log that.
3. A bare exception object — or ``str(exc)`` / ``repr(exc)`` — as a POSITIONAL arg is refused: the
   sink strips only ``exc_info=`` / ``logger.exception(...)``, NOT a ``%``-arg, so the exception
   message (which can carry third-party/model text) survives. Log ``type(exc).__name__``.

This is a structural bar-raiser over the sink's caps, not a guarantee. It does not follow content
laundered through a helper's return value across functions, round-tripped through a container
element, or interpolated into an f-string variable before logging. Nested functions are independent
scopes and do not inherit enclosing taint. The directory is resolved relative to this file (never
the CWD).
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


def _tainted_names(args: list[ast.expr], tainted_locals: set[str]) -> list[str]:
    tainted = _DENYLIST | tainted_locals
    hits: list[str] = []
    for arg in args:
        for sub in ast.walk(arg):
            name = None
            if isinstance(sub, ast.Name):
                name = sub.id
            elif isinstance(sub, ast.Attribute):
                name = sub.attr
            if name in tainted:
                hits.append(name)
    return hits


# AugAssign is included: ``q += premise`` folds denied content INTO q, so it must taint q too (a
# ``q = ""; q += premise; log(q)`` sequence would otherwise launder past a plain-Assign-only model).
_AssignmentNode = ast.Assign | ast.AnnAssign | ast.AugAssign


class _ScopeCollector(ast.NodeVisitor):
    """Collect assignments and calls without sharing local state across function bodies."""

    def __init__(self) -> None:
        self.scopes: list[tuple[list[_AssignmentNode], list[ast.Call]]] = [([], [])]
        self._assignments, self._calls = self.scopes[0]

    def visit_Assign(self, node: ast.Assign) -> None:
        self._assignments.append(node)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._assignments.append(node)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self._assignments.append(node)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        self._calls.append(node)
        self.generic_visit(node)

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        self.visit(node.args)
        if node.returns is not None:
            self.visit(node.returns)
        for type_param in node.type_params:
            self.visit(type_param)

        outer_scope = self._assignments, self._calls
        self._assignments, self._calls = [], []
        self.scopes.append((self._assignments, self._calls))
        for statement in node.body:
            self.visit(statement)
        self._assignments, self._calls = outer_scope

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)


def _is_direct_alias(value: ast.expr, tainted_locals: set[str]) -> bool:
    if isinstance(value, ast.Name):
        return value.id in _DENYLIST or value.id in tainted_locals
    if isinstance(value, ast.Attribute):
        return value.attr in _DENYLIST
    return (
        isinstance(value, ast.Subscript)
        and isinstance(value.value, ast.Name)
        and (value.value.id in _DENYLIST or value.value.id in tainted_locals)
    )


def _plain_unpack_names(target: ast.expr) -> set[str]:
    if isinstance(target, ast.Name):
        return {target.id}
    if not isinstance(target, (ast.Tuple, ast.List)):
        return set()
    return {name for element in target.elts for name in _plain_unpack_names(element)}


def _assignment_taint(node: _AssignmentNode, tainted_locals: set[str]) -> set[str]:
    if node.value is None or not _is_direct_alias(node.value, tainted_locals):
        return set()
    if isinstance(node, (ast.AnnAssign, ast.AugAssign)):  # both carry a single target
        return {node.target.id} if isinstance(node.target, ast.Name) else set()

    direct_names = {target.id for target in node.targets if isinstance(target, ast.Name)}
    if not isinstance(node.value, ast.Name):
        return direct_names
    unpacked_names = {
        name
        for target in node.targets
        if isinstance(target, (ast.Tuple, ast.List))
        for name in _plain_unpack_names(target)
    }
    return direct_names | unpacked_names


def _tainted_locals(assignments: list[_AssignmentNode]) -> set[str]:
    tainted: set[str] = set()
    while True:
        discovered = {name for node in assignments for name in _assignment_taint(node, tainted)}
        if discovered <= tainted:
            return tainted
        tainted.update(discovered)


def _log_call_offenses(node: ast.Call, path: str, tainted_locals: set[str]) -> list[str]:
    if not isinstance(node.func, ast.Attribute):
        return []
    if node.func.attr not in _LOG_METHODS or not _receiver_is_logger(node.func.value):
        return []

    loc = f"{path}:{node.lineno}"
    msg_index = 1 if node.func.attr == "log" else 0
    offenders: list[str] = []
    if len(node.args) > msg_index:
        offense = _message_offense(node.args[msg_index])
        if offense is not None:
            offenders.append(f"{loc}: {offense}")
    offenders.extend(
        f"{loc}: {offense}"
        for arg in node.args[msg_index + 1 :]
        if (offense := _exception_arg_offense(arg)) is not None
    )
    values = [*node.args, *(keyword.value for keyword in node.keywords)]
    offenders.extend(
        f"{loc}: log arg references tainted '{name}' (R-PII-1)"
        for name in _tainted_names(values, tainted_locals)
    )
    return offenders


def scan_source(text: str, path: str) -> list[str]:
    collector = _ScopeCollector()
    collector.visit(ast.parse(text))
    offenders: list[str] = []
    for assignments, calls in collector.scopes:
        tainted_locals = _tainted_locals(assignments)
        for call in calls:
            offenders.extend(_log_call_offenses(call, path, tainted_locals))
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
