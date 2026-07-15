"""Run a document parser in a one-shot child process with a hard timeout (ADR-0019).

The native parsers (pypdfium2, lxml) can hang or segfault on a crafted file — uninterruptible from a
batch worker thread (no SIGALRM on Windows), and a segfault would kill the whole server and drop the
in-flight batch (INV-4/5). This decorator isolates each binary parse in a child process it can
hard-``terminate``: text stays in-process (no spawn cost, wrap only the binary parsers). It carries
only ``bytes``/``str`` in and our own ``ParseResult``/typed error out — never unpickling a
document-authored object graph (INV-7). A hang or crash becomes a fail-closed review row (INV-4).
"""

from __future__ import annotations

import multiprocessing as mp
from typing import TYPE_CHECKING

from ghirbal.domain.cv import ParseResult
from ghirbal.domain.errors import ExtractionError, GhirbalError, ResourceLimitExceeded

if TYPE_CHECKING:
    from multiprocessing.connection import Connection

    from ghirbal.application.ports.document import DocumentParser

_CTX = mp.get_context("spawn")  # deterministic across platforms; no inherited state in the child


def _worker(conn: Connection, inner: DocumentParser, data: bytes, filename: str) -> None:
    try:
        conn.send(("ok", inner.parse(data, filename)))
    except GhirbalError as exc:
        conn.send(("raise", exc))  # our own typed, safe-message error — re-raised in the parent
    except BaseException as exc:  # noqa: BLE001 — a native/unknown failure; send only the type name
        conn.send(("error", type(exc).__name__))
    finally:
        conn.close()


class SubprocessDocumentParser:
    def __init__(self, inner: DocumentParser, *, timeout_seconds: float) -> None:
        # No default: the single source is Settings.parse_timeout_seconds, always injected by the
        # composition root — a default here would be a second copy that could silently drift.
        self._inner = inner
        self._timeout = timeout_seconds

    def parse(self, data: bytes, filename: str) -> ParseResult:
        parent_conn, child_conn = _CTX.Pipe(duplex=False)
        proc = _CTX.Process(target=_worker, args=(child_conn, self._inner, data, filename))
        proc.start()
        child_conn.close()  # the parent keeps only its own end
        try:
            if not parent_conn.poll(self._timeout):  # nothing yet -> the child is hung
                raise ResourceLimitExceeded(f"{filename}: parse exceeded {self._timeout}s")
            try:
                message = parent_conn.recv()
            except EOFError as exc:  # the child died (segfault) without sending
                raise ExtractionError(f"{filename}: parser crashed") from exc
        finally:
            if proc.is_alive():
                proc.terminate()
            proc.join()
            parent_conn.close()
        return _resolve(message, filename)


def _resolve(message: tuple[object, ...], filename: str) -> ParseResult:
    kind = message[0]
    if kind == "ok" and isinstance(message[1], ParseResult):
        return message[1]
    if kind == "raise" and isinstance(message[1], GhirbalError):
        raise message[1]
    raise ExtractionError(f"{filename}: parser failed ({message[1] if len(message) > 1 else '?'})")
