"""Typed, layered settings loaded at the edge (R-CFG-1).

Precedence: built-in defaults < GHIRBAL_* environment. Unknown keys are rejected;
``host`` is constrained to loopback (INV-1, R-SEC-1); user data lives under the OS
application-data directory, never beside the executable (R-CFG-1).
"""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})
_BROWSER_HOSTS = ["localhost", "127.0.0.1"]  # single source for Host/Origin allow-listing


def _default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME") or "."
    return Path(base) / "Ghirbal"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GHIRBAL_", extra="forbid")

    host: str = "127.0.0.1"
    port: int = 8756
    data_dir: Path = _default_data_dir()
    max_cv_bytes: int = 2_000_000  # CV upload budget (R-SEC-2)

    @field_validator("host")
    @classmethod
    def _loopback_only(cls, value: str) -> str:
        if value not in _LOOPBACK:
            raise ValueError(f"host must be loopback (INV-1); got {value!r}")
        return value

    @property
    def db_path(self) -> Path:
        return self.data_dir / "ghirbal.db"

    @property
    def allowed_hosts(self) -> list[str]:
        return list(_BROWSER_HOSTS)


def load_settings() -> Settings:
    return Settings()
