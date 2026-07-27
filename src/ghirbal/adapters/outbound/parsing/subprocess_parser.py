"""Run a document parser in a one-shot child process with a hard timeout (ADR-0019).

The native parsers (PyMuPDF, lxml) can hang or segfault on a crafted file — uninterruptible from a
batch worker thread (no SIGALRM on Windows), and a segfault would kill the whole server and drop the
in-flight batch (INV-4/5). This decorator isolates each binary parse in a child process it can
hard-``terminate``: text stays in-process (no spawn cost, wrap only the binary parsers). It carries
only ``bytes``/``str`` in and our own ``ParseResult``/typed error out — never unpickling a
document-authored object graph (INV-7). A hang or crash becomes a fail-closed review row (INV-4).

The hard timeout is a WALL measured from ``proc.start()``, so it bounds child-interpreter spawn and
parser-library import (pymupdf/lxml) as well as the parse itself: on a cold or AV-throttled machine
the first spawn eats a slice of the budget, so ``parse_timeout_seconds`` buys spawn+import+parse
headroom, not parse time alone.
"""

from __future__ import annotations

import logging
import multiprocessing as mp
import pickle
from typing import TYPE_CHECKING

from ghirbal.application.ports.document import RoutableParser
from ghirbal.domain.cv import ParseResult
from ghirbal.domain.errors import ExtractionError, GhirbalError, ResourceLimitExceeded

if TYPE_CHECKING:
    from multiprocessing.connection import Connection
    from multiprocessing.process import BaseProcess

    from ghirbal.application.ports.document import DocumentParser

logger = logging.getLogger(__name__)

_CTX = mp.get_context("spawn")  # deterministic across platforms; no inherited state in the child
# terminate()/kill() normally reaps in milliseconds; a quarter-second per stage absorbs scheduler/AV
# jitter while bounding worst-case cleanup after the deadline to ~0.5s (never an unbounded join).
_TERMINATION_GRACE_SECONDS = 0.25


def _worker(conn: Connection, inner: DocumentParser, data: bytes, filename: str) -> None:
    try:
        conn.send(("ok", inner.parse(data, filename)))
    except GhirbalError as exc:
        conn.send(("raise", exc))  # our own typed, safe-message error — re-raised in the parent
    except BaseException as exc:  # noqa: BLE001 — a native/unknown failure; send only the type name
        conn.send(("error", type(exc).__name__))
    finally:
        conn.close()


def _stop(proc: BaseProcess) -> None:
    """Bounded, escalating stop — NEVER an unbounded join in the REQUEST path (INV-4). A native-hung
    child that ignores terminate() must not hang the hard-timeout this module exists to provide:
    terminate() -> join(grace) -> kill() -> join(grace); if it STILL will not die, stop waiting and
    log (the parse already fails closed to a review row). On Windows — the product's target — kill()
    IS terminate() (both call TerminateProcess: multiprocessing's Popen.kill is Popen.terminate), so
    the second stage only re-issues the same syscall; the terminate->kill escalation bites solely on
    POSIX (SIGTERM then SIGKILL). CEILING (documented, not covered): a truly unkillable child logs
    parser_process_unreaped and stays alive, and multiprocessing's atexit reaper joins every live
    child WITHOUT a timeout at interpreter shutdown — the in-request wall stays bounded, but that
    residual hang is deferred to exit. It re-issues terminate() first (the child is daemonic, see
    parse), so only a child that ignores TerminateProcess/SIGTERM can still hold exit. In-flight
    parses of a WELL-BEHAVED child no longer do. Process-TREE containment is deferred on
    purpose: our parsers (PyMuPDF/lxml) spawn no children, so there is no tree to contain — add a
    Windows Job Object / POSIX process group (reusing bootstrap/_winjob) only if a forking parser is
    introduced.
    """
    if not proc.is_alive():
        proc.join(timeout=0)
        return
    proc.terminate()
    proc.join(timeout=_TERMINATION_GRACE_SECONDS)
    if not proc.is_alive():
        return
    logger.warning("event=parser_terminate_escalated")
    proc.kill()
    proc.join(timeout=_TERMINATION_GRACE_SECONDS)
    if proc.is_alive():  # an unkillable native state — do not block forever; the parse fails closed
        logger.error("event=parser_process_unreaped")


class SubprocessDocumentParser:
    def __init__(self, inner: DocumentParser, *, timeout_seconds: float) -> None:
        # No default: the single source is Settings.parse_timeout_seconds, always injected by the
        # composition root — a default here would be a second copy that could silently drift.
        # The spawn context PICKLES `inner` on every parse, so the wrapped parser MUST be picklable:
        # a module-level class with no open handle, lock or client in its state. That contract is
        # invisible in the port, and an adapter that breaks it (an OCR/vision parser holding a
        # session, anything wrapping httpx.Client) starts cleanly and then reports EVERY CV of its
        # format as "could not read the file" — a wrong cause, per CV, at request time (red-team).
        # Prove it ONCE here so the mistake is a startup crash the developer reads, not a silent
        # misdiagnosis the recruiter acts on (INV-4: never a confidently wrong answer).
        try:
            pickle.dumps(inner)
        except Exception as exc:  # noqa: BLE001 -- pickle raises Pickling/Type/Attribute/RecursionError
            raise ValueError(
                f"{type(inner).__name__} is not picklable; the spawn worker requires it"
            ) from exc
        self._inner = inner
        self._timeout = timeout_seconds

    @property
    def SUPPORTED_SUFFIXES(self) -> frozenset[str]:
        """A wrapper owns no format: it accepts exactly what it wraps, so the registry can be built
        from the DEPLOYED parsers rather than from the bare ones (R-ARCH-5). A parser that declares
        none cannot be routed at all, so this says so loudly instead of answering "no extensions" --
        a wrapper that quietly claimed an empty set would drop its format out of the routing table
        and every CV of that format would come back "unsupported file type" (INV-4)."""
        if not isinstance(self._inner, RoutableParser):
            raise TypeError(f"{type(self._inner).__name__} declares no SUPPORTED_SUFFIXES")
        return self._inner.SUPPORTED_SUFFIXES

    def parse(self, data: bytes, filename: str) -> ParseResult:
        parent_conn, child_conn = _CTX.Pipe(duplex=False)
        try:
            proc = _CTX.Process(target=_worker, args=(child_conn, self._inner, data, filename))
            # DAEMONIC on purpose: multiprocessing's atexit reaper JOINS every non-daemon child with
            # no timeout, so quitting mid-batch froze the app for the rest of the parse budget
            # (measured: 5.5s of a 6s parse, up to the shipped 10s default) after "event=shutdown"
            # was logged, with nothing to explain it. It TERMINATES a daemon child. Safe here:
            # the child owns no state worth draining (one answer on one pipe) and spawns no children
            # of its own, and our bounded _stop() below is still the primary reaper.
            proc.daemon = True
            proc.start()
        except Exception as exc:  # noqa: BLE001 -- a spawn/pickle/OS start failure must not leak the
            parent_conn.close()  # pipe handles it opened; fail closed to a review row (INV-4).
            child_conn.close()
            raise ExtractionError(f"{filename}: parser could not start") from exc
        child_conn.close()  # the parent keeps only its own end
        try:
            if not parent_conn.poll(self._timeout):  # nothing yet -> the child is hung
                raise ResourceLimitExceeded(f"{filename}: parse exceeded {self._timeout}s")
            try:
                message = parent_conn.recv()
            except EOFError as exc:  # the child died (segfault) without sending
                raise ExtractionError(f"{filename}: parser crashed") from exc
        finally:
            _stop(proc)  # bounded terminate/kill escalation, never an unbounded join (INV-4)
            parent_conn.close()
        return _resolve(message, filename)


def _resolve(message: tuple[object, ...], filename: str) -> ParseResult:
    kind = message[0]
    if kind == "ok" and isinstance(message[1], ParseResult):
        return message[1]
    if kind == "raise" and isinstance(message[1], GhirbalError):
        raise message[1]
    raise ExtractionError(f"{filename}: parser failed ({message[1] if len(message) > 1 else '?'})")
