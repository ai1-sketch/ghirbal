"""Entry point: start the local server on loopback (INV-1)."""

from __future__ import annotations

import uvicorn

from ghirbal.bootstrap.composition import build_application
from ghirbal.bootstrap.logging_config import configure_logging
from ghirbal.bootstrap.settings import load_settings


def main() -> None:
    # Load once at the edge, then install logging BEFORE anything is built, so every adapter runs
    # inside the logging regime (ADR-0020). log_config=None stops uvicorn clobbering ours.
    settings = load_settings()
    configure_logging(settings)
    app = build_application(settings)
    uvicorn.run(app.api, host=settings.host, port=settings.port, log_config=None)


if __name__ == "__main__":
    main()
