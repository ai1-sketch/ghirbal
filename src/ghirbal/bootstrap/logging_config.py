"""One-time logging configuration (ADR-0020) — local, bounded, and PII-safe by construction.

Configured ONCE from ``__main__.main()`` before ``build_application()``. The no-content guarantee
(R-PII-1 / R-OBS-1: never a CV / rubric / model fragment or secret in a log) is STRUCTURAL, not a
matter of call-site discipline:

- ``NamespaceFilter`` drops every record that is not ours (``ghirbal.*``) or uvicorn's, so a
  third-party library's own message body (a parser echoing a fragment) can never reach disk.
- ``SafeFormatter`` strips exception messages (emitting only the type + frame locations — traceback
  frames are static source positions, never runtime data), escapes control characters (kills log
  injection), and hard-caps the line length (a whole-CV dump is structurally impossible).

So even ``exc_info=True`` and ``logger.exception(...)`` are safe anywhere — those two leak vectors
(exception text, third-party bodies) are closed at the SINK. The THIRD vector — content passed as a
legitimate ``%``-arg (``logger.info("x=%s", premise)``) — the sink BOUNDS but does not strip: each
argument is capped at ``_MAX_ARG`` (so no single field can flood the file or push the fields after
it off the line), while keeping a value out of the log entirely is still the ``check_no_cv_in_logs``
taint gate (a name-denylist over log args) enforced in CI, not the formatter. Local handlers only
(INV-1); the log is bounded by rotation (R-SEC-2 / R-DATA-3) that fails LOUD, never silent.
"""

from __future__ import annotations

import io
import logging
import logging.handlers
import shutil
import sys
import time
import traceback
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING

# The correlation ids live in the application layer so adapters + the batch runner can set them
# without a reverse-layer import; the sink (here, in bootstrap) only reads them (ADR-0020).
from ghirbal.application.correlation import job_id_var, request_id_var

if TYPE_CHECKING:
    from ghirbal.bootstrap.settings import Settings

__all__ = ["configure_logging", "job_id_var", "request_id_var"]

_ALLOWED_ROOTS = frozenset({"ghirbal", "uvicorn"})
_MAX_LINE = 2000  # a formatted line longer than this is truncated — no payload can be dumped
# ...and no SINGLE %-arg may approach that. Truncating only the ASSEMBLED line let one
# attacker-influenced field push every fixed field that follows it off the end: a 2400-char URL
# path produced an ERROR line with no status=, no duration_ms= and no exc_type/frames block at all
# (2015 B/request — a ~10x flood of a bounded log that also evicts the INV-8 approval record). A
# per-ARG bound is the structural fix, because it holds for every call site at the sink (R-OBS-1).
_MAX_ARG = 256
_MAX_BYTES = 5_000_000
_BACKUP_COUNT = 3  # 5 MB x (3 + 1) ≈ 20 MB hard cap (R-SEC-2 / R-DATA-3)
_MAX_FRAMES = 12
_MAX_CAUSES = 3  # bounded chain walk: the wrapped library fault, and what wrapped IT
_FMT = "%(asctime)s %(levelname)s %(name)s request_id=%(request_id)s job_id=%(job_id)s %(message)s"

# Escape everything a tainted value could use to forge/disguise a log line: every C0 control + DEL,
# the Unicode line breaks that str.splitlines()/editors treat as newlines (NEL U+0085, LS U+2028,
# PS U+2029), and the bidi embeddings/overrides/isolates that visually reorder a rendered line
# (U+202A-U+202E, U+2066-U+2069). Newline/CR/tab get readable escapes; the rest \xHH / \uXXXX.
# (red-team hardening — the route= and ext= fields carry attacker-influenced free text.)
_BEYOND_C0 = (
    0x85,
    0x2028,
    0x2029,
    0x202A,
    0x202B,
    0x202C,
    0x202D,
    0x202E,
    0x2066,
    0x2067,
    0x2068,
    0x2069,
)
_CONTROL_MAP: dict[int, str] = {i: f"\\x{i:02x}" for i in range(0x20)}
_CONTROL_MAP[0x7F] = "\\x7f"
_CONTROL_MAP.update({0x09: "\\t", 0x0A: "\\n", 0x0D: "\\r"})
_CONTROL_MAP.update({cp: f"\\u{cp:04x}" for cp in _BEYOND_C0})


class CorrelationFilter(logging.Filter):
    """Stamp the current correlation ids onto every record (never rejects)."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        record.job_id = job_id_var.get()
        return True


class NamespaceFilter(logging.Filter):
    """Only our own + uvicorn's records reach a handler; third-party message bodies are dropped."""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.name.split(".", 1)[0] in _ALLOWED_ROOTS


def _frames_of(tb: TracebackType | None) -> str:
    """Source positions only — file name, line, function. Never an interpolated value."""
    return "|".join(
        f"{Path(f.filename).name}:{f.lineno}:{f.name}"
        for f in traceback.extract_tb(tb)[-_MAX_FRAMES:]
    )


def _capped(arg: object) -> object:
    """Bound one log argument by what it RENDERS to. The length is kept, so a cut value is never
    mistaken for the whole.

    The RENDERED text, not ``isinstance(arg, str)``: capping only ``str`` left the hole open for
    every other type, and composition's own startup line logs ``settings.data_dir`` — a ``Path``.
    MEASURED with that exact line: a 4000-char data_dir passed as a Path produced a 2014-char line
    ending in ``...truncated=1``, with both ``model_context_size=`` and the
    ``inference_timeout_seconds=`` after it destroyed; the identical value passed as a ``str``
    capped cleanly and every field survived.
    """
    if isinstance(arg, bool | int | float):
        # Left alone so %d / %05.1f keep working. Honest ceiling: a bignum with 4000 digits WOULD
        # be uncapped — no call site passes one, and _MAX_LINE still bounds the assembled line.
        return arg
    try:
        text = arg if isinstance(arg, str) else str(arg)
    except Exception:  # noqa: BLE001 — a raising __str__ would otherwise LOSE the whole record
        return f"<unrenderable {type(arg).__name__}>"
    if len(text) > _MAX_ARG:
        return f"{text[:_MAX_ARG]}...arglen={len(text)}"
    return arg  # short: hand back the ORIGINAL so %r/%s render it exactly as the call site meant


class SafeFormatter(logging.Formatter):
    """Formats a record so no CV/rubric/model content can appear (R-PII-1), regardless of level."""

    def formatException(
        self,
        ei: tuple[type[BaseException], BaseException, TracebackType | None]
        | tuple[None, None, None],
    ) -> str:
        # Only exception TYPES and frame locations — never a message, raised or chained.
        exc_type = ei[0]
        type_name = exc_type.__qualname__ if exc_type is not None else "?"
        parts = [f"exc_type={type_name} frames={_frames_of(ei[2])}"]
        # ...but DO walk the __cause__ chain. R-ARCH-2 requires every adapter to re-raise a typed
        # port error `from` the library exception, so the informative type is ALWAYS the cause and
        # NEVER the raised one: disk-full, database-locked and database-corrupt — three
        # operationally OPPOSITE faults — emitted byte-identical lines (red-team). A class name and
        # a source position can carry no CV byte, which is ADR-0020's own reason for keeping frames.
        cause = ei[1].__cause__ if ei[1] is not None else None
        for _ in range(_MAX_CAUSES):
            if cause is None:
                break
            parts.append(
                f"cause_type={type(cause).__qualname__} "
                f"cause_frames={_frames_of(cause.__traceback__)}"
            )
            # The CLASS is not enough on its own: sqlite3 raises OperationalError for disk-full,
            # database-locked AND database-corrupt, and R-ARCH-2 wraps all three at the same site —
            # so the three lines stayed byte-identical even after the chain walk. `sqlite_errorname`
            # is the field that separates them (SQLITE_FULL | SQLITE_BUSY | SQLITE_CORRUPT). It is
            # an enum NAME, so it carries no CV byte — ADR-0020's own reason for keeping frames.
            code = getattr(cause, "sqlite_errorname", None)
            if isinstance(code, str):
                parts.append(f"cause_code={code}")
            cause = cause.__cause__
        return " ".join(parts)

    def format(self, record: logging.LogRecord) -> str:
        # Bound each %-arg BEFORE interpolation, then restore the record: every handler shares this
        # formatter, so the swap must not leave a mutated record behind (the cap is deterministic,
        # so both handlers still emit identical bytes).
        original = record.args
        if isinstance(original, tuple):
            record.args = tuple(_capped(arg) for arg in original)
        elif isinstance(original, Mapping):
            # `logger.info("%(v)s", {...})` is the OTHER shape logging accepts. No call site uses it
            # today (checked by AST over every log call in src/), but skipping it made the cap a
            # property of the call sites rather than of the sink — and the docstring above claims
            # the structural version (R-OBS-1).
            record.args = {key: _capped(value) for key, value in original.items()}
        try:
            line = super().format(record)  # uses the overridden formatException for exc_info
        finally:
            record.args = original
        line = line.translate(_CONTROL_MAP)  # single-line + injection-safe
        if len(line) > _MAX_LINE:
            line = line[:_MAX_LINE] + "...truncated=1"
        return line


class ResilientRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """A rotating sink that can neither fail SILENTLY nor eat the history it already retained.

    On Windows an ordinary reader — a ``Get-Content -Wait`` tail, an AV real-time scan, a backup
    agent, the operator opening the file — holds ghirbal.log without FILE_SHARE_DELETE, so
    ``os.rename`` fails. The stdlib handler then loses BOTH ways, measured: every later record
    re-enters ``doRollover``, which cascade-deletes a backup slot BEFORE the rename it is about to
    fail (4 files collapsed to 2, 64% of retained records destroyed), and nothing is reported at
    all, because ``raiseExceptions=False`` makes ``handleError`` a no-op (485 of 500 records
    dropped in silence). Both halves are closed here — and both matter because this file is the
    ONLY home of the INV-8 ``rubric_approved`` audit line and the INV-4 needs_review WARNINGs.
    """

    _degraded = False  # sticky per handler: one stderr line per process, never a per-record spray

    def _open(self) -> io.TextIOWrapper:
        # Self-heal a vanished directory (a cleanup tool, an unmounted removable data_dir): the
        # mkdir in configure_logging runs once, at startup, so without this file logging dies
        # permanently and silently the moment the directory goes away.
        Path(self.baseFilename).parent.mkdir(parents=True, exist_ok=True)
        return super()._open()

    def rotate(self, source: str, dest: str) -> None:
        try:
            super().rotate(source, dest)
        except OSError:
            # The rename is blocked by another process's share mode, which we cannot fix — but READ
            # and WRITE are still permitted under it, only DELETE/rename is not. Copy the bytes to
            # the slot and truncate in place: history is preserved, the 20 MB cap still holds, and
            # the base file is small again so the NEXT record does not re-enter the cascade.
            with open(source, "rb") as src, open(dest, "wb") as dst:  # noqa: PTH123 — stdlib paths
                shutil.copyfileobj(src, dst)
            with open(source, "r+b") as base:  # noqa: PTH123
                base.truncate(0)
            self._report("rename_blocked")

    def handleError(self, record: logging.LogRecord) -> None:
        _ = record  # the record itself is never echoed — it may carry a legitimate %-arg (R-PII-1)
        self._report(type(sys.exc_info()[1]).__name__)

    def _report(self, reason: str) -> None:
        if self._degraded:
            return
        self._degraded = True
        # Straight to stderr, not through logging: this IS the failing sink, so a record here would
        # recurse. Content-free by construction — an event name and an exception/reason type.
        sys.stderr.write(f"ghirbal event=log_sink_degraded reason={reason}\n")


def _build_handlers(log_file: Path) -> list[logging.Handler]:
    formatter = SafeFormatter(_FMT, datefmt="%Y-%m-%dT%H:%M:%SZ")
    formatter.converter = time.gmtime  # UTC, unambiguous across machines
    correlation = CorrelationFilter()
    namespace = NamespaceFilter()
    file_handler: logging.Handler = ResilientRotatingFileHandler(
        log_file, maxBytes=_MAX_BYTES, backupCount=_BACKUP_COUNT, encoding="utf-8", delay=True
    )
    stream_handler: logging.Handler = logging.StreamHandler(sys.stderr)
    handlers: list[logging.Handler] = [file_handler, stream_handler]
    for handler in handlers:
        handler.setFormatter(formatter)  # all handlers share the sink formatter (exc_text cache)
        handler.addFilter(correlation)
        handler.addFilter(namespace)
    return handlers


def _log_file_writable(log_file: Path) -> bool:
    """Open the sink ONCE to find out whether it works. ``delay=True`` defers the first open to the
    first record, so a dead sink (a directory squatting on the path, a deny-write ACL, a full disk)
    otherwise surfaces nowhere at all: configure_logging returns fine, every later record is
    swallowed, and the bounded file F060 exists to give a stuck recruiter never appears."""
    try:
        with log_file.open("a", encoding="utf-8"):
            return True
    except OSError:
        return False


def configure_logging(settings: Settings) -> None:
    """Install the local, bounded, PII-safe logging regime on the root logger. Call ONCE, early."""
    with suppress(OSError):  # reported below rather than raised: stderr logging must still install
        settings.log_dir.mkdir(parents=True, exist_ok=True)
    writable = _log_file_writable(settings.log_file)
    logging.raiseExceptions = False  # a formatting error must never spray record args to stderr

    root = logging.getLogger()
    # Idempotent — never double-attach. Close each handler as it is dropped: a RotatingFileHandler
    # that has emitted holds an open file (delay=True only defers the FIRST open), and leaking it
    # blocks tmp-dir cleanup on Windows when a test reconfigures logging (F280).
    for handler in root.handlers[:]:
        root.removeHandler(handler)
        handler.close()
    root.setLevel(settings.log_level)
    for handler in _build_handlers(settings.log_file):
        root.addHandler(handler)

    # Our middleware logs one clean request line; uvicorn's access lines would duplicate it.
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

    if not writable:
        # A defence you cannot confirm is running is a defence you should not claim: say so on the
        # channel that DOES work (stderr), so the operator learns the file is dead now rather than
        # when they go looking for a startup_failed line that was never written (INV-4).
        logging.getLogger(__name__).critical("event=log_file_unavailable")
