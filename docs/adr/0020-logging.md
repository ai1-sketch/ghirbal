# 0020 — Project-wide logging: stdlib, no port, PII-safe by construction
- Status: Accepted
- Date: 2026-07-14

## Context
Ghirbal had **no logging** — any failure was diagnosed by guessing. We need professional, project-wide
diagnostics under hard constraints: **R-PII-1 / R-OBS-1** (logs carry IDs/durations/error-codes,
**never** CV / rubric / model content or secrets), **INV-1** (local only — no telemetry/network),
**R-SEC-2 / R-DATA-3** (bounded, rotating), **INV-4** (fail-closed events must be *visible*), hexagonal
purity, and **no new dependency** (H-8 — the founder is away → Python **stdlib only**). Designed by a
3-perspective workflow (minimal / observability / a fresh **Fable** perspective) + an adversarial
lead-architect synthesis.

The decisive insight (from the Fable perspective): the real content-leak vector is **not our own log
statements** (we control those via an allowlist) — it is **exception text** (`str(exc)`, chained
`__cause__` from pypdfium2 / python-docx / `JSONDecodeError` / `UnicodeDecodeError`) and **third-party
log message bodies** (a parser lib logging a document fragment). Call-site discipline cannot stop
either. So the no-content guarantee must be **structural, at the sink**.

## Decision

1. **Python stdlib `logging`, NO port.** Module loggers (`logging.getLogger(__name__)`); configured
   **once** in a new `bootstrap/logging_config.py`, called from `__main__.main()` **before**
   `build_application()` (dictConfig mutates global state — never at import time, never in
   `composition.py`, which tests import). A `LoggerPort` is rejected (R-CODE-9): stdlib logging already
   *is* the seam (code depends on the `getLogger` facade; bootstrap supplies handlers/formatter), and a
   port would invite a divergent "test logger" that bypasses the sanitizing sink — reopening the leak.
   **The domain logs nothing** (logging is I/O *about* the program, not a capability the domain needs);
   fail-closed *decisions* live in `application/`, which is exactly where INV-4 visibility belongs.

2. **The no-content guarantee is structural (the load-bearing decision), R-PII-1 / R-OBS-1:**
   - **`NamespaceFilter`** on every handler — only records whose logger name starts with `ghirbal` or
     `uvicorn` reach disk; every third-party message body is dropped.
   - **`SafeFormatter`** on every handler — `formatException` is overridden to emit **only**
     `exc_type=<qualname>` + frame locations (`file:line:func`), dropping the exception message and all
     chained messages (traceback frames render static *source lines*, never interpolated data); `format`
     escapes C0 control chars (kills log injection) and hard-caps the line length (a whole-CV dump is
     structurally impossible). `logging.raiseExceptions = False` so a formatting error can't spray args.
   - Defense-in-depth for our own statements: a **safe-scalar allowlist** of loggable fields; lazy
     `%`-args (ruff `G`/`LOG`); reason codes computed from known state, never from the exception; and a
     new AST gate `scripts/check_no_cv_in_logs.py` that fails on interpolated first-args and on
     taint-denylisted argument names (`text, prompt, grammar, content, blocks, quotes, payload, data,
     raw, filename, cv_id, error`).

3. **`cv_id` / `filename` are NEVER logged — raw, hashed, or sanitized.** They are caller-supplied
   (`AnalyzeRequest.cv_id`, `BatchCv.cv_id`, the upload filename), may be a person's name/email, and a
   filename is a log-injection vector (newlines are legal). Correlation uses **server-generated tokens**
   only: `request_id` (HTTP, echoed as `X-Request-Id`), `job_id` + `cv_index` (batch ordinal),
   `scorecard_id`. A filename contributes **`ext` only** (`Path(name).suffix`, mapped to a known set or
   `other`). Hashing was rejected: it still *processes* PII, needs salt machinery, and is reversible for
   low-entropy ids; server tokens are strictly simpler *and* safer, and the operator maps a token back
   to their own `cv_id` via the in-memory response, never the log.

4. **Correlation:** two module-level `contextvars.ContextVar` (`request_id`, `job_id`, default `"-"`),
   stamped onto every record by a `CorrelationFilter`. The HTTP middleware mints `request_id`; the batch
   worker sets `job_id` as its first line (contextvars do **not** cross the manually-spawned thread).

5. **Level policy:** ERROR = a unit of work died unexpectedly (`exc_info=True` is safe — the sink strips
   the message); **WARNING = every INV-4 fail-closed event** (the primary signal); INFO = one line per
   unit of work + lifecycle/audit + one startup line (records effective non-sensitive config, R-CFG-1);
   DEBUG = stage internals, off by default and **content-free even there** (the guarantee must not
   depend on the level). Fields come only from the safe-scalar allowlist. *(Currently a **reserved
   tier**: no `logger.debug` call sites exist yet, so `GHIRBAL_LOG_LEVEL=DEBUG` only makes uvicorn
   chattier, not Ghirbal's own lines — any future DEBUG line must stay content-free scalars.)*

6. **Format + destinations:** single-line **logfmt** (`ts level logger request_id=… job_id=… event=… k=v`),
   UTC. Two **local** handlers: `RotatingFileHandler` (5 MB × 3 backups ≈ **20 MB hard cap**,
   `encoding=utf-8`, `delay=True`) under `%LOCALAPPDATA%\Ghirbal\logs\` (R-CFG-1, R-SEC-2/R-DATA-3) +
   `StreamHandler(stderr)`. **No Socket/HTTP/SMTP/SysLog/Datagram/Queue-to-network handler — ever**
   (INV-1). uvicorn is started with `log_config=None` so it can't clobber ours; its loggers propagate
   into our handlers/filter; `uvicorn.access` is set to WARNING (our middleware already logs one clean
   request line).

## Consequences
- Any failure is diagnosable from a bounded, correlated, greppable local log — with **zero** CV/rubric/
  model content by construction, not by reviewer vigilance (R-PII-1 / R-OBS-1).
- INV-1 stays intact (two local handlers, no network handler class; enforced by a handler-audit test and
  the existing offline socket guard). No new dependency (H-8). Domain stays pure; import-linter untouched.
- The explicit **redacted diagnostic-export** R-PII-1/R-OBS-1 also call for is a documented **follow-up**
  (a plain zip of the already-redacted log dir behind an explicit click) — out of scope here.

## Alternatives considered & rejected
- **`LoggerPort`** — over-engineering (R-CODE-9); invites a test sink that bypasses the sanitizer.
- **JSON logs** — needs a dep or hand-rolled escaping for no query benefit on a solo local tool; a
  trivial later formatter swap (a concrete payoff of the no-port design).
- **Logging `cv_id` hashed** (all three proposals suggested it) — still processes PII, needs salt,
  reversible for low-entropy ids. **Sanitized** — fixes injection, not PII. Server tokens beat both.
- **`QueueHandler`/async logging** — ceremony for one local process writing tiny lines to SSD.
- **Call-site-discipline-only no-content** — leaves the exception-text and third-party-body vectors open.

## Risks / edge cases the implementer must watch
1. **`record.exc_text` is cached across handlers** — the first formatter to run wins. **Every** handler
   must use `SafeFormatter`; a test asserts it (the subtlest failure mode here).
2. `NamespaceFilter` drops non-`ghirbal`/`uvicorn` diagnostics (e.g. `asyncio`) from disk — accepted for
   R-PII-1; widen to a specific logger name only if truly needed, never to "all".
3. Stripping exception messages loses third-party detail — recovered via `exc_type` + our own
   `reason_code` / digest fields (`status_code`, `raw_len`, `raw_sha8`).
4. The batch worker must set `job_id` at loop start or its lines lose correlation (they won't leak).
5. A crash in `load_settings()` before `configure_logging` prints an unsanitized traceback to stderr —
   acceptable: a config error at the very edge with no CV in scope.
6. Windows rollover contention (AV file lock) with `raiseExceptions=False` may briefly exceed the cap;
   `delay=True` shrinks the window. Do not build file-locking machinery.
