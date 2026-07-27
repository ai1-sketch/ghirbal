"""One-time logging configuration (ADR-0020) — local, bounded, and PII-safe by construction.

Configured ONCE from ``__main__.main()`` before ``build_application()``. The no-content guarantee
(R-PII-1 / R-OBS-1: never a CV / rubric / model fragment or secret in a log) is STRUCTURAL, not a
matter of call-site discipline:

- ``NamespaceFilter`` drops every record that is not ours (``ghirbal.*``) or uvicorn's, so a
  third-party library's own message body (a parser echoing a fragment) can never reach disk.
- ``SafeFormatter`` strips exception messages (emitting only the type + frame locations — traceback
  frames are static source positions, never runtime data), neutralises BOTH log-injection axes —
  the hostile CHARACTER family (Unicode Cf/Cc/Zl/Zp, by property; see ``_CONTROL_MAP``) and the
  record grammar's own DELIMITERS (see ``_FIELD_MAP``) — and hard-caps the line length (a whole-CV
  dump is structurally impossible).

So even ``exc_info=True`` and ``logger.exception(...)`` are safe anywhere — those two leak vectors
(exception text, third-party bodies) are closed at the SINK. The THIRD vector — content passed as a
legitimate ``%``-arg (``logger.info("x=%s", premise)``) — the sink NEUTRALISES and BOUNDS but does
not strip: every argument goes through ``_field`` (both delimiters escaped, then capped at
``_MAX_ARG``, so no single field can forge a field, flood the file, or push the fields after it off
the line), while keeping a value out of the log entirely is still the ``check_no_cv_in_logs`` taint
gate (a name-denylist over log args) enforced in CI, not the formatter. Local handlers only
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
import unicodedata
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

_UNICODE_MAX = 0x110000
_LATIN1_MAX = 0x100  # \xHH is enough below this
_BMP_MAX = 0x10000  # ...\uXXXX below this, \UXXXXXXXX above (Python's own escape spellings)
# THE definition of "a character that can hide or forge structure": Unicode format (Cf), control
# (Cc), line separator (Zl) and paragraph separator (Zp). The domain's own strip_invisible answers
# to the same four categories — it is the project's reference implementation of the property-based
# shape, and text_sanitize.py's docstring already claims the log sink escapes "the same
# structure-affecting set". Written here rather than imported ONLY because the domain's constant is
# module-private and pyright strict refuses reportPrivateUsage across packages. The two are held
# EQUAL by test_logging_canary.py, in a test that derives the family from unicodedata itself rather
# than from either module — so a drift on EITHER side reds CI on the day it is introduced.
_INVISIBLE_CATEGORIES = frozenset({"Cf", "Cc", "Zl", "Zp"})


def _escape(codepoint: int) -> str:
    if codepoint < _LATIN1_MAX:
        return f"\\x{codepoint:02x}"
    if codepoint < _BMP_MAX:
        return f"\\u{codepoint:04x}"
    return f"\\U{codepoint:08x}"


# THE CHARACTER AXIS of log injection, defined by the PROPERTY that makes a code point dangerous —
# never by a list of the members someone thought of. Generated from the same Unicode categories the
# domain's strip_invisible uses (Cf/Cc/Zl/Zp): every C0 control and DEL, the C1 block, the line and
# paragraph separators str.splitlines()/editors treat as newlines, every bidi mark/embedding/
# override/isolate, the zero-widths, U+FEFF, and the U+E0000 Tags block that text_sanitize.py itself
# names an instruction-smuggling vector.
#
# It used to be `range(0x20) + 0x7F + a twelve-member hand list`, which passed 192 of the family's
# 237 members through RAW (MEASURED) — U+200B, U+200E, U+061C, U+FEFF, U+00AD and every Tags code
# point among them. Adding those twelve was the class reproducing itself in its own remediation: a
# longer list is still a list, and the 238th member ships the next hole. The sweep of all 1.1M code
# points costs 148 ms once at import (MEASURED) and is deliberately eager — a lazy per-code-point
# lookup is cheaper to import and dearer to RUN (~12 M unicodedata calls over one full 20 MB log).
_CONTROL_MAP: dict[int, str] = {
    cp: _escape(cp)
    for cp in range(_UNICODE_MAX)
    if unicodedata.category(chr(cp)) in _INVISIBLE_CATEGORIES
}
# Readable spellings for the three a human actually reads back; still single-line, still escaped.
_CONTROL_MAP.update({0x09: "\\t", 0x0A: "\\n", 0x0D: "\\r"})

# THE DELIMITER AXIS of the SAME grammar. _FMT is a space/`=`-delimited record, so a value carrying
# either forges a FIELD, not merely a line: `GET /%20status%3D200%20event%3Drequest_done` arrives at
# middleware.py as the DECODED `request.url.path` and wrote `status=200 event=request_done` into the
# file that holds the INV-8 rubric_approved audit line (MEASURED). Neither delimiter is in the
# character family above, so escaping the family alone left this wide open.
#
# Applied to the ARGUMENTS only, in _field(): the message TEMPLATE is a source literal
# (check_no_cv_in_logs refuses an f-string/.format()/BinOp there, so its `=` and spaces are ours),
# and the arguments are the untrusted half. Doing it at the sink is what makes it hold for every
# call site structurally rather than by call-site discipline — the same argument the per-arg cap
# already makes (R-OBS-1).
_FIELD_MAP: dict[int, str] = {0x20: _escape(0x20), 0x3D: _escape(0x3D)}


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


def _field(arg: object) -> object:
    """Make ONE log argument safe to put in a record: neutralise the grammar, then bound the length.

    The untrusted half of every record passes through here, so both properties hold for every call
    site by construction rather than by discipline (R-OBS-1).

    The RENDERED text, not ``isinstance(arg, str)``: capping only ``str`` left the hole open for
    every other type, and composition's own startup line logs ``settings.data_dir`` — a ``Path``.
    MEASURED with that exact line: a 4000-char data_dir passed as a Path produced a 2014-char line
    ending in ``...truncated=1``, with both ``model_context_size=`` and the
    ``inference_timeout_seconds=`` after it destroyed; the identical value passed as a ``str``
    capped cleanly and every field survived. The length is kept in the marker, so a cut value is
    never mistaken for the whole.
    """
    if isinstance(arg, bool | int | float):
        # Left alone so %d / %05.1f keep working, and a number can hold neither delimiter. Honest
        # ceiling: a bignum with 4000 digits WOULD be uncapped — no call site passes one, and
        # _MAX_LINE still bounds the assembled line.
        return arg
    try:
        text = arg if isinstance(arg, str) else str(arg)
    except Exception:  # noqa: BLE001 — a raising __str__ would otherwise LOSE the whole record
        return f"<unrenderable {type(arg).__name__}>"
    # Escape BEFORE the cap, so the cap's own `...arglen=` marker (ours, a real field) survives and
    # the bound is measured on the text that actually reaches the line.
    text = text.translate(_FIELD_MAP)
    if len(text) > _MAX_ARG:
        return f"{text[:_MAX_ARG]}...arglen={len(text)}"
    return text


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
            record.args = tuple(_field(arg) for arg in original)
        elif isinstance(original, Mapping):
            # `logger.info("%(v)s", {...})` is the OTHER shape logging accepts. No call site uses it
            # today (checked by AST over every log call in src/), but skipping it made the cap a
            # property of the call sites rather than of the sink — and the docstring above claims
            # the structural version (R-OBS-1).
            record.args = {key: _field(value) for key, value in original.items()}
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
