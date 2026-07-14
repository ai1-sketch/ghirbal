"""Composition root — the ONLY place that wires concrete adapters (R-ARCH-3).

As adapters (inference, persistence, parsers, exporters) are implemented, they are
constructed here and injected — each behind its port (R-ARCH-2).
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import FastAPI

from ghirbal.adapters.inbound.http.app import create_app
from ghirbal.bootstrap.settings import Settings, load_settings


@dataclass(frozen=True)
class Application:
    settings: Settings
    api: FastAPI


def build_application() -> Application:
    settings = load_settings()
    api = create_app()
    return Application(settings=settings, api=api)
