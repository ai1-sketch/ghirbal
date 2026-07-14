"""Typed, layered settings loaded at the edge (R-CFG-1).

Precedence: built-in defaults < GHIRBAL_* environment. Unknown keys are rejected,
and ``host`` is constrained to loopback so the server can never bind externally
(INV-1, R-SEC-1) — even if someone sets GHIRBAL_HOST=0.0.0.0.
"""

from __future__ import annotations

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GHIRBAL_", extra="forbid")

    host: str = "127.0.0.1"
    port: int = 8756

    @field_validator("host")
    @classmethod
    def _loopback_only(cls, value: str) -> str:
        if value not in _LOOPBACK:
            raise ValueError(f"host must be loopback (INV-1); got {value!r}")
        return value


def load_settings() -> Settings:
    return Settings()
