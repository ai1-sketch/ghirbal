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
legitimate ``%``-arg (``logger.info("x=%s", premise)``) — the sink does NOT strip (it escapes
control chars + caps the line, not the value); that one is prevented by the ``check_no_cv_in_logs``
taint gate (a name-denylist over log args) enforced in CI, not by the formatter. Local handlers
only (INV-1); the log is bounded by rotation (R-SEC-2 / R-DATA-3).
"""

from __future__ import annotations

import logging
import logging.handlers
import sys
import time
import traceback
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
_MAX_BYTES = 5_000_000
_BACKUP_COUNT = 3  # 5 MB x (3 + 1) ≈ 20 MB hard cap (R-SEC-2 / R-DATA-3)
_MAX_FRAMES = 12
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


class SafeFormatter(logging.Formatter):
    """Formats a record so no CV/rubric/model content can appear (R-PII-1), regardless of level."""

    def formatException(
        self,
        ei: tuple[type[BaseException], BaseException, TracebackType | None]
        | tuple[None, None, None],
    ) -> str:
        # Only the exception TYPE and frame locations — never the message or any chained message.
        exc_type = ei[0]
        type_name = exc_type.__qualname__ if exc_type is not None else "?"
        frames = traceback.extract_tb(ei[2])[-_MAX_FRAMES:]
        where = "|".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in frames)
        return f"exc_type={type_name} frames={where}"

    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)  # uses the overridden formatException for exc_info
        line = line.translate(_CONTROL_MAP)  # single-line + injection-safe
        if len(line) > _MAX_LINE:
            line = line[:_MAX_LINE] + "...truncated=1"
        return line


def _build_handlers(log_file: Path) -> list[logging.Handler]:
    formatter = SafeFormatter(_FMT, datefmt="%Y-%m-%dT%H:%M:%SZ")
    formatter.converter = time.gmtime  # UTC, unambiguous across machines
    correlation = CorrelationFilter()
    namespace = NamespaceFilter()
    file_handler: logging.Handler = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=_MAX_BYTES, backupCount=_BACKUP_COUNT, encoding="utf-8", delay=True
    )
    stream_handler: logging.Handler = logging.StreamHandler(sys.stderr)
    handlers: list[logging.Handler] = [file_handler, stream_handler]
    for handler in handlers:
        handler.setFormatter(formatter)  # all handlers share the sink formatter (exc_text cache)
        handler.addFilter(correlation)
        handler.addFilter(namespace)
    return handlers


def configure_logging(settings: Settings) -> None:
    """Install the local, bounded, PII-safe logging regime on the root logger. Call ONCE, early."""
    settings.log_dir.mkdir(parents=True, exist_ok=True)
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
