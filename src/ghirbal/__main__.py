"""Entry point: start the local server on loopback (INV-1), and — when a model is configured —
start and own a local llama-server first, so `python -m ghirbal` launches the whole product with
one command (R-RUN-2)."""

from __future__ import annotations

import logging
from contextlib import suppress
from pathlib import Path

import uvicorn

from ghirbal.bootstrap.composition import Application, build_application
from ghirbal.bootstrap.logging_config import configure_logging
from ghirbal.bootstrap.model_server import LlamaServerSupervisor
from ghirbal.bootstrap.runtime_facts import NO_RUNTIME
from ghirbal.bootstrap.settings import Settings, load_settings

# A fixed "ghirbal.*" name, NOT __name__: run as `python -m ghirbal` this module's __name__ is
# "__main__", whose root NamespaceFilter drops (ADR-0020) — a startup_failed line logged under it
# would never reach the file, defeating the whole reason for logging it (F060).
logger = logging.getLogger("ghirbal.__main__")


def _supervisor(settings: Settings) -> LlamaServerSupervisor:
    return LlamaServerSupervisor(
        model_path=Path(settings.model_path),
        llama_dir=Path(settings.llama_dir),
        host=settings.host,
        port=settings.model_port,
        gpu_policy=settings.gpu_policy,
        gpu_device=settings.gpu_device,
        min_gpu_free_mib=settings.min_gpu_free_mib,  # operator knob, not a ctor default (R-CFG-1)
        context_size=settings.model_context_size,
        # The FIRST wall a slow CPU box hits is the model LOAD, not an inference: a 2.6 GB Q4 GGUF
        # off a cold disk can exceed 180 s and the app then refuses to launch with no knob to widen
        # (the inference wall is second in line). Single-sourced on Settings like context_size.
        health_timeout=settings.model_load_timeout_seconds,
        expected_sha256=settings.inference_model_sha256,  # hard-checked against the file at start
    )


def main() -> None:
    # Load once at the edge, then install logging BEFORE anything is built, so every adapter runs
    # inside the logging regime (ADR-0020). log_config=None stops uvicorn clobbering ours.
    try:
        settings = load_settings()
    except Exception:
        # Config is the startup failure a non-technical recruiter is MOST likely to hit (a leftover
        # setx variable, a moved model path, a half-set pair) and it was the one class that left
        # nothing on disk, because it raises before configure_logging (red-team). model_construct()
        # skips validation and takes the built-in defaults, so the log dir resolves to the standard
        # app-data path even when the operator's own config is unloadable. If even that fails there
        # is nothing further to try — the original error still reaches stderr and the exit code.
        with suppress(Exception):
            configure_logging(Settings.model_construct())
            logger.critical("event=startup_failed stage=config", exc_info=True)
        raise
    configure_logging(settings)

    supervisor = _supervisor(settings) if settings.model_path else None
    app: Application | None = None
    try:
        if supervisor is not None:
            supervisor.start()  # blocks until llama-server is healthy, or raises
            if settings.inference_url:
                # The managed server's base_url replaces inference_url just below, so an
                # operator-set GHIRBAL_INFERENCE_URL is ignored. Say so: silently discarding an
                # operator's explicit config is the loud-config failure INV-4/R-CFG-1 forbid. The
                # override direction is safe (managed = VERIFIED provenance), so this warns, not
                # rejects. PII-safe — no URL content (R-PII-1). (F114)
                logger.warning("event=inference_url_ignored reason=managed_llama_server_active")
            # Stamp provenance from the model that ACTUALLY loaded, not a static config value
            # (INV-6). Re-CONSTRUCT rather than model_copy: model_copy skips every validator, and
            # this is the one write to the one field that carries INV-1 (loopback-only) — an
            # invariant hole with nothing in CI to catch the next edit (red-team).
            settings = Settings.model_validate(
                settings.model_dump()
                | {
                    "inference_url": supervisor.base_url,
                    "inference_model_sha256": supervisor.model_sha256,
                }
            )
        # ONE typed seam carries every measured runtime fact — the model digest we took ourselves,
        # the llama.cpp build read from the binary's own --version (not the operator-controlled
        # GHIRBAL_LLAMA_DIR name), the compute plan, the child's per-launch credential, and whether
        # the OS could PROVE our child owns the model port. They are arguments, never settings, so
        # env cannot forge any of them (INV-6, red-team).
        #
        # RE-DERIVED here rather than reusing what start() returned: ownership is a fact with a
        # lifetime, and the child can die between the health probe and this line. runtime_facts()
        # re-measures, so a dead/stolen port degrades model_trust to ASSERTED instead of every
        # scorecard of the run inheriting VERIFIED from a constructor.
        app = build_application(
            settings,
            runtime=supervisor.runtime_facts() if supervisor is not None else NO_RUNTIME,
        )
        uvicorn.run(
            app.api,
            host=settings.host,
            port=settings.port,
            log_config=None,
            # No proxy sits in front of a loopback bind, so no forwarded header may ever be
            # believed — uvicorn defaults proxy_headers=True and trusts 127.0.0.1, which is EVERY
            # client here, so any local process could set scope["client"]/["scheme"] (INV-1,
            # R-SEC-1). server_header=False stops advertising the version on every response.
            proxy_headers=False,
            server_header=False,
        )
    except BaseException:
        # Every documented startup failure — a stale llama-server already on the model port (a
        # failure mode the project treats as routine), a model SHA mismatch, a moved exe, the web
        # port already bound — otherwise surfaces ONLY on live stderr, so a recruiter whose app
        # won't start has nothing to send. Log it to the bounded file (SafeFormatter emits exc_type
        # + frames only, never a message — R-PII-1), then re-raise UNCHANGED so the exit code and
        # the console traceback are as before (INV-4: log AND propagate, never swallow). (F060)
        #
        # BaseException, not Exception: uvicorn answers a bind failure with `sys.exit(3)`, and
        # SystemExit does NOT inherit Exception — so "the web port already bound", the single most
        # common desktop startup failure and one this comment claims to cover, was the one case
        # that never reached the file (red-team). Ctrl+C during a long model load now lands here
        # too, which is useful and still re-raised unchanged.
        logger.critical("event=startup_failed", exc_info=True)
        raise
    finally:
        # Bookend composition's event=startup, so the log shows the process ENDED and not merely
        # that it started (a failed run now leaves startup_failed + shutdown, never silence).
        # uvicorn has returned by here, so the composed adapters can release what they own
        # (R-ARCH-3); then stop the model server we started. NESTED so a raising close() (disk I/O,
        # a second Ctrl+C in this window) can NEVER skip supervisor.stop() — an orphaned llama
        # holds the model port and blocks the next startup by design. stop() is idempotent, so it is
        # safe even after a start() that failed before spawning a child (red-team).
        logger.info("event=shutdown")
        try:
            if app is not None:
                app.close()
        except Exception:
            # The shutdown-side twin of event=startup_failed. A raising close() — a disk I/O error
            # on the sqlite WAL, the exact case the best-effort walk exists for — otherwise leaves
            # a console traceback and a log file showing only `event=shutdown`, which reads as a
            # CLEAN exit. Log AND propagate, never swallow (INV-4).
            logger.critical("event=shutdown_failed", exc_info=True)
            raise
        finally:
            if supervisor is not None:
                supervisor.stop()


if __name__ == "__main__":
    main()
