"""Entry point: start the local server on loopback (INV-1)."""

from __future__ import annotations

import uvicorn

from ghirbal.bootstrap.composition import build_application


def main() -> None:
    app = build_application()
    uvicorn.run(app.api, host=app.settings.host, port=app.settings.port)


if __name__ == "__main__":
    main()
