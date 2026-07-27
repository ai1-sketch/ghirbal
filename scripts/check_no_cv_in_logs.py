"""Fail if any log call could carry CV/rubric/model content (R-PII-1 / R-OBS-1, ADR-0020).

Defense-in-depth over the structural sink (``logging_config.SafeFormatter`` / ``NamespaceFilter``),
which strips ``exc_info=`` and caps the line but does NOT strip a ``%``-arg. Three AST checks over
``src/ghirbal``:

1. The message must be a plain literal with lazy ``%``-args — never an f-string, ``.format()`` or a
   computed ``BinOp``, all of which interpolate at the call site (also R-OBS-1).
2. No argument may reference a taint-denylisted identifier (CV text/bytes, prompt, grammar, model
   output, evidence quotes, DB payload, filename, cv_id, error string, the child-log ring), and none
   may be a BARE content-bearing aggregate (``scorecard``, ``rubric``, ``block``…) whose default
   dataclass repr dumps every field. Taint follows direct aliases in the same scope: derive a safe
   scalar (``ext``, ``size``, an id) OUTSIDE the call and log that instead.
3. An exception reaching an arg IN ANY SHAPE — ``exc``, ``str(exc)[:200]``, ``f"{exc}"``,
   ``exc.args[0]`` — is refused; ``type(exc).__name__`` is the one blessed extractor.

Both name sets are DERIVED FROM THE MODULE, never a fixed list, because a fixed list dies to a
rename: receivers = the five conventional names + every ``logging.getLogger(...)`` binding;
exception names = the four conventional ones + every ``except ... as <name>`` (``e``, the commonest
of all, was not among the four). ``main()`` prints how many log calls it INSPECTED and fails closed
on zero — a FILE counter cannot tell a green from a green over calls it never recognised.

A bar-raiser over the sink, not a guarantee. Residuals: content laundered through a helper's return,
a container element, an f-string variable, or REFORMATTED onto its own line (``x = text.lower()``).
The last is a precision trade — tainting every expression that MENTIONS denied content would also
refuse today's PII-safe derivations (``len(result.text)``, ``Path(cv.filename).suffix``), and a
noisy guard gets disarmed (ADR-0025). Nested functions are independent scopes.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # scripts/ is not a package (see _gate)
from _gate import report  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src" / "ghirbal"
SCOPE_FLOOR = 60  # measured 74 log calls (2026-07-26); a PARTIAL receiver rename must be loud too

_LOG_METHODS = frozenset(
    {"debug", "info", "warning", "warn", "error", "exception", "critical", "fatal", "log"}
)
_LOG_RECEIVERS = {"logger", "log", "_logger", "LOGGER", "_log"}
# Content-bearing AGGREGATES. The denylist below names content FIELDS, so `logger.info("sc=%s",
# scorecard)` was invisible while dumping `evidence_quotes` — the applicant's own words — via the
# dataclass's DEFAULT repr (red-team). Only a BARE reference is refused: `rubric.version` is fine.
_AGGREGATE_NAMES = frozenset(
    [
        "scorecard",
        "scorecards",
        "card",
        "rubric",
        "block",
        "cv",
        "document",
        "requirement",
        "requirements",
        "notes",
        "completion",
        "response",
        "result",
        "item",
        "items",
    ]
)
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
    # The grounding path's raw text (the sink does NOT strip a %-arg). Raw-content names only: model
    # text is `notes.text` (caught by "text"); "jd_context" is omitted — it appears in safe
    # transforms (`bool(jd_context)`) a coarse name-match would false-flag.
    "premise",
    "hypothesis",
    "evidence_quotes",  # the applicant's own cited words (a ScoredRequirement attr) — R-PII-1
}
# Conventional exception names whose str() carries a message the sink does NOT strip. A HINT only:
# it lacked `e`, so a rename walked every shape 3. closes — unioned with the module's own bindings.
_EXC_NAMES = frozenset({"exc", "err", "exception", "ex"})
# The logging kwargs the sink DOES neutralise — not %-args, so they are exempt from the arg checks.
_SINK_STRIPPED_KWARGS = frozenset({"exc_info", "stack_info", "stacklevel"})


def logger_bindings(tree: ast.Module) -> set[str]:
    """Every name bound to a ``logging.getLogger(...)`` call — a five-NAME allowlist let
    ``lg = logging.getLogger(__name__)`` skip the guard while the sink still wrote it (red-team).
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        value = node.value
        if not (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Attribute)
            and value.func.attr == "getLogger"
        ):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        names.update(t.id for t in targets if isinstance(t, ast.Name))
        names.update(t.attr for t in targets if isinstance(t, ast.Attribute))
    return names


def exception_bindings(tree: ast.Module) -> set[str]:
    """Every name the module binds with ``except ... as <name>`` — exact, so `e`/`oserr` count."""
    return {h.name for h in ast.walk(tree) if isinstance(h, ast.ExceptHandler) and h.name}


def _receiver_is_logger(recv: ast.expr, receivers: frozenset[str]) -> bool:
    if isinstance(recv, ast.Name):
        return recv.id in receivers
    if isinstance(recv, ast.Attribute):
        return recv.attr in receivers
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


def _is_exception_type_name(arg: ast.expr) -> bool:
    """``type(exc).__name__`` — the ONE blessed way to name an exception in a log call."""
    return (
        isinstance(arg, ast.Attribute)
        and arg.attr == "__name__"
        and isinstance(arg.value, ast.Call)
        and isinstance(arg.value.func, ast.Name)
        and arg.value.func.id == "type"
    )


def _exception_arg_offense(arg: ast.expr, exc_names: frozenset[str]) -> str | None:
    """Flag an exception reaching a log arg in ANY shape, or str()/repr() of anything.

    STRUCTURAL, not shape-matched: the check read only the TOP-LEVEL node, so the three idiomatic
    ways to bound a message — ``str(exc)[:200]``, ``f"{exc}"``, ``exc.args[0]`` — passed while the
    sink emitted them verbatim (red-team). ``exc_names`` is per module, not a fixed four.
    """
    if _is_exception_type_name(arg):
        return None
    for sub in ast.walk(arg):
        if isinstance(sub, ast.Name) and sub.id in exc_names:
            return f"exception '{sub.id}' reaches a log arg; log type(exc).__name__ instead"
    if (
        isinstance(arg, ast.Call)
        and isinstance(arg.func, ast.Name)
        and arg.func.id in ("str", "repr")
    ):
        return f"{arg.func.id}(...) as a log arg stringifies into the message; derive a safe scalar"
    return None


def _aggregate_arg_offense(arg: ast.expr) -> str | None:
    """Flag a BARE content-bearing aggregate as a log arg (its default repr dumps every field)."""
    if not isinstance(arg, (ast.Name, ast.Attribute)):
        return None
    name = arg.id if isinstance(arg, ast.Name) else arg.attr
    if name in _AGGREGATE_NAMES:
        return f"aggregate '{name}' as a log arg dumps every field (repr) — log an id (R-PII-1)"
    return None


def _tainted_names(args: list[ast.expr], tainted_locals: set[str]) -> list[str]:
    tainted = _DENYLIST | tainted_locals
    hits: list[str] = []
    for arg in args:
        for sub in ast.walk(arg):
            if isinstance(sub, ast.Name) and sub.id in tainted:
                hits.append(sub.id)
            elif isinstance(sub, ast.Attribute) and sub.attr in tainted:
                hits.append(sub.attr)
    return hits


# AugAssign: ``q = ""; q += premise; log(q)`` folds denied content INTO q (a plain-Assign-only
# model launders it).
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


def _is_log_call(node: ast.Call, receivers: frozenset[str]) -> bool:
    return (
        isinstance(node.func, ast.Attribute)
        and node.func.attr in _LOG_METHODS
        and _receiver_is_logger(node.func.value, receivers)
    )


def _log_call_offenses(
    node: ast.Call, path: str, tainted_locals: set[str], exc_names: frozenset[str]
) -> list[str]:
    if not isinstance(node.func, ast.Attribute):  # guaranteed by _is_log_call; narrows the type
        return []
    loc = f"{path}:{node.lineno}"
    msg_index = 1 if node.func.attr == "log" else 0
    offenders: list[str] = []
    if len(node.args) > msg_index:
        offense = _message_offense(node.args[msg_index])
        if offense is not None:
            offenders.append(f"{loc}: {offense}")
    # `exc_info=`/`stack_info=` ARE stripped by the sink — only %-args carry the message through.
    value_args = [
        *node.args[msg_index + 1 :],
        *(kw.value for kw in node.keywords if kw.arg not in _SINK_STRIPPED_KWARGS),
    ]
    offenders.extend(
        f"{loc}: {offense}"
        for arg in value_args
        for offense in (_exception_arg_offense(arg, exc_names), _aggregate_arg_offense(arg))
        if offense is not None
    )
    all_values = [*node.args, *(kw.value for kw in node.keywords)]
    offenders.extend(
        f"{loc}: log arg references tainted '{name}' (R-PII-1)"
        for name in _tainted_names(all_values, tainted_locals)
    )
    return offenders


def scan_module(text: str, path: str) -> tuple[list[str], int]:
    """(offenses, number of log calls INSPECTED) — the count is what makes a green observable."""
    tree = ast.parse(text)
    receivers = frozenset(_LOG_RECEIVERS) | frozenset(logger_bindings(tree))
    # `except ValueError as e: logger.error("d=%s", str(e)[:200])` is the shape a future dev writes,
    # and `e` was not one of the four conventional names — so the names come from the module.
    exc_names = _EXC_NAMES | frozenset(exception_bindings(tree))
    collector = _ScopeCollector()
    collector.visit(tree)
    offenders: list[str] = []
    log_calls = 0
    for assignments, calls in collector.scopes:
        tainted_locals = _tainted_locals(assignments)
        for call in calls:
            if not _is_log_call(call, receivers):
                continue
            log_calls += 1
            offenders.extend(_log_call_offenses(call, path, tainted_locals, exc_names))
    return offenders, log_calls


def scan_source(text: str, path: str) -> list[str]:
    return scan_module(text, path)[0]


def main() -> int:
    print(f"scanning for CV-in-log risks: {SRC}")
    offenders: list[str] = []
    scanned = 0
    log_calls = 0
    for path in sorted(SRC.rglob("*.py")):
        scanned += 1
        try:
            found, calls = scan_module(path.read_text(encoding="utf-8"), str(path))
        except (OSError, SyntaxError) as exc:  # unreadable/unparseable source fails closed
            offenders.append(f"{path}: cannot parse ({type(exc).__name__}) — fail closed")
            continue
        offenders.extend(found)
        log_calls += calls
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
    # A FILE counter cannot tell "inspected 54 log calls" from "recognised none of them" (red-team),
    # and NON-ZERO cannot tell 74 from 3 — a rename of MOST receivers reads the same. Ratchet both.
    print(f"scanned {scanned} files for CV-in-log risk")
    return report(log_calls, SCOPE_FLOOR, "log calls")


if __name__ == "__main__":
    sys.exit(main())
