"""Entry point: start the local server on loopback (INV-1), and — when a model is configured —
start and own a local llama-server first, so `python -m ghirbal` launches the whole product with
one command (R-RUN-2)."""

from __future__ import annotations

import logging
from pathlib import Path

import uvicorn

from ghirbal.bootstrap.composition import Application, build_application
from ghirbal.bootstrap.logging_config import configure_logging
from ghirbal.bootstrap.model_server import LlamaServerSupervisor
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
        context_size=settings.model_context_size,
        expected_sha256=settings.inference_model_sha256,  # hard-checked against the file at start
    )


def main() -> None:
    # Load once at the edge, then install logging BEFORE anything is built, so every adapter runs
    # inside the logging regime (ADR-0020). log_config=None stops uvicorn clobbering ours. A crash
    # in load_settings() above cannot be logged — the ADR's risk #5 excuses only that earlier gap.
    settings = load_settings()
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
            # Stamp provenance from the model that ACTUALLY loaded, not a static config
            # value (INV-6).
            settings = settings.model_copy(
                update={
                    "inference_url": supervisor.base_url,
                    "inference_model_sha256": supervisor.model_sha256,
                }
            )
        # supervisor_hashed is the ONLY source of VERIFIED provenance: we hashed the served bytes
        # ourselves. It's an argument, never a setting, so env can't forge it (INV-6, red-team).
        app = build_application(settings, supervisor_hashed=supervisor is not None)
        uvicorn.run(app.api, host=settings.host, port=settings.port, log_config=None)
    except Exception:
        # Every documented startup failure — a stale llama-server already on the model port (a
        # failure mode the project treats as routine), a model SHA mismatch, a moved exe, the web
        # port already bound — otherwise surfaces ONLY on live stderr, so a recruiter whose app
        # won't start has nothing to send. Log it to the bounded file (SafeFormatter emits exc_type
        # + frames only, never a message — R-PII-1), then re-raise UNCHANGED so the exit code and
        # the console traceback are as before (INV-4: log AND propagate, never swallow). (F060)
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
        finally:
            if supervisor is not None:
                supervisor.stop()


if __name__ == "__main__":
    main()
