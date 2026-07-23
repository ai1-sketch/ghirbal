"""Entry point: start the local server on loopback (INV-1), and — when a model is configured —
start and own a local llama-server first, so `python -m ghirbal` launches the whole product with
one command (R-RUN-2)."""

from __future__ import annotations

from pathlib import Path

import uvicorn

from ghirbal.bootstrap.composition import Application, build_application
from ghirbal.bootstrap.logging_config import configure_logging
from ghirbal.bootstrap.model_server import LlamaServerSupervisor
from ghirbal.bootstrap.settings import Settings, load_settings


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
    # inside the logging regime (ADR-0020). log_config=None stops uvicorn clobbering ours.
    settings = load_settings()
    configure_logging(settings)

    supervisor = _supervisor(settings) if settings.model_path else None
    if supervisor is not None:
        supervisor.start()  # blocks until llama-server is healthy, or raises
        # Stamp provenance from the model that ACTUALLY loaded, not a static config value (INV-6).
        settings = settings.model_copy(
            update={
                "inference_url": supervisor.base_url,
                "inference_model_sha256": supervisor.model_sha256,
            }
        )
    app: Application | None = None
    try:
        # supervisor_hashed is the ONLY source of VERIFIED provenance: we hashed the served bytes
        # ourselves. It's an argument, never a setting, so env can't forge it (INV-6, red-team).
        app = build_application(settings, supervisor_hashed=supervisor is not None)
        uvicorn.run(app.api, host=settings.host, port=settings.port, log_config=None)
    finally:
        # uvicorn has returned by here, so the composed adapters can release what they own
        # (R-ARCH-3); then stop the model server we started. NESTED so a raising close() (disk
        # I/O, a second Ctrl+C in this window) can NEVER skip supervisor.stop() — an orphaned
        # llama-server holds the model port and blocks the next startup by design (red-team).
        try:
            if app is not None:
                app.close()
        finally:
            if supervisor is not None:
                supervisor.stop()


if __name__ == "__main__":
    main()
