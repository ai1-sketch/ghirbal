"""Typed, layered settings loaded at the edge (R-CFG-1).

Precedence: built-in defaults < GHIRBAL_* environment. R-CFG-1 also names a versioned config
file (with a ``config_version``) and CLI flags above env; both layers are DELIBERATELY deferred
until a packaged installer exists (R-PKG-1). A single-user local app driven by a handful of env
vars has no operator surface for them yet, so env is the only operator layer today — by choice,
not oversight (H-6). ``host`` is constrained to loopback (INV-1, R-SEC-1); user data lives under
the OS application-data directory, never beside the executable (R-CFG-1).

``extra="forbid"`` rejects an unknown **kwarg**, but NOT an unknown env var: pydantic-settings'
env source only looks up fields we declare, so a mistyped ``GHIRBAL_*`` would otherwise be silently
ignored -- the operator's only real path. ``load_settings`` therefore validates the raw environment
against the declared fields before Pydantic resolves their values.
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from pathlib import Path, PureWindowsPath
from urllib.parse import urlparse

from pydantic import ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from ghirbal.domain.limits import LOOPBACK_HOSTS, MAX_CV_BYTES
from ghirbal.domain.value_objects import ZERO_SHA256

# The bind host and the browser trusted-host allow-list are the SAME loopback set. ``::1`` used to
# be accepted for binding but is absent here, so binding to it made TrustedHostMiddleware reject
# every `[::1]` request (400) and produced malformed `http://::1:PORT` URLs — accepted-then-bricked.
# 127.0.0.1 + localhost cover loopback fully, so ::1 is simply not a supported host (rejected).
_BROWSER_HOSTS = list(LOOPBACK_HOSTS)
_LOOPBACK = frozenset(LOOPBACK_HOSTS)
_MAX_PORT = 65535
_SHA256_HEX_LEN = 64  # a SHA-256 digest is 64 hex chars


def _default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    if base:
        return Path(base) / "Ghirbal"
    # No platform data-dir env (macOS, a stock Linux shell): a stable ABSOLUTE per-user path, never
    # a CWD-relative "." — the scorecard DB must not follow wherever the app happens to be launched
    # from (R-CFG-1: user data lives under the app-data dir, never beside the executable/CWD).
    return Path.home() / ".local" / "share" / "Ghirbal"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GHIRBAL_", extra="forbid")

    host: str = "127.0.0.1"
    port: int = 8756
    data_dir: Path = _default_data_dir()
    max_cv_bytes: int = MAX_CV_BYTES  # CV upload budget (R-SEC-2), single-sourced in domain.limits

    # Local model server. Empty -> the fake backend (no model wired yet).
    inference_url: str = ""  # e.g. http://127.0.0.1:8080 (llama.cpp's llama-server)
    inference_model_id: str = "gemma-4-e2b"
    inference_model_sha256: str = ZERO_SHA256  # from the model manifest; stamped as provenance
    # NOTE: there is deliberately NO "sha verified" setting here. Whether the app hashed the served
    # bytes is an in-process fact known only to the supervisor, passed to build_application as an
    # argument — never config, so env can't forge a VERIFIED provenance (red-team, INV-6).

    # The entailment model that grounds each claim in its own evidence (ADR-0027). Both empty ->
    # no checker, and the grounding check is a no-op: it can only ever ADD a review, so an
    # unconfigured install scores exactly as it did before, never a silent pass.
    entailment_model_path: str = ""  # the mDeBERTa-v3-xnli ONNX (fp32 — int8 was measured broken)
    entailment_tokenizer_path: str = ""  # its tokenizer.json

    log_level: str = "INFO"  # -> GHIRBAL_LOG_LEVEL; DEBUG..CRITICAL (ADR-0020)
    parse_timeout_seconds: float = 10.0  # hard wall for a binary parse in its subprocess (ADR-0019)
    # Hard wall for one inference HTTP round trip to the local llama-server (F068). 120 matches the
    # backend ctor default; composition passes this so an operator can widen it for a slow CPU box
    # or tighten it, instead of it being hardcoded in the adapter.
    inference_timeout_seconds: float = 120.0

    # Managed model runtime (ADR-0021). model_path set -> the app starts + supervises a local
    # llama-server; empty -> the fake backend (or a manually-run server via inference_url).
    model_path: str = ""  # path to the GGUF
    llama_dir: str = ""  # dir holding the cpu/ and vulkan/ llama-server.exe builds
    model_port: int = 18080  # loopback port for the managed llama-server (distinct from `port`)
    gpu_policy: str = "auto"  # auto | cpu | gpu — CPU-first, auto-offload to a GPU (R-RUN-2)
    gpu_device: str = ""  # optional device-name substring to force (e.g. "RTX") when auto mispicks
    # 32768: measured to hold the JD context + 84 CV blocks + the reasoning pass with room to spare,
    # at +170 MB of KV cache over 8192 — a rounding error on a recruiter's laptop (ADR-0022 §9).
    model_context_size: int = 32768

    @field_validator("host")
    @classmethod
    def _loopback_only(cls, value: str) -> str:
        if value not in _LOOPBACK:
            raise ValueError(f"host must be loopback (INV-1); got {value!r}")
        return value

    @field_validator("port", "model_port")
    @classmethod
    def _valid_port(cls, value: int, info: ValidationInfo) -> int:
        # `port` (web) and `model_port` (managed llama-server) share one range check;
        # info.field_name keeps each message field-specific, so one body governs both (F260).
        if not 1 <= value <= _MAX_PORT:
            raise ValueError(
                f"{info.field_name} must be 1..{_MAX_PORT} (R-CFG-1, R-SEC-2); got {value!r}"
            )
        return value

    @field_validator("data_dir")
    @classmethod
    def _local_absolute_data_dir(cls, value: Path) -> Path:
        path_text = str(value)
        if PureWindowsPath(path_text).drive.startswith("\\\\") or path_text.startswith(
            ("\\\\", "//")
        ):
            raise ValueError(
                f"data_dir must be a local absolute path (INV-1, R-DATA-3); got {value!r}"
            )
        if not value.is_absolute():
            raise ValueError(f"data_dir must be absolute (R-CFG-1); got {value!r}")
        # Accepted detection ceiling (INV-1): mapped drives need WinAPI, so they are not checked.
        return value

    @field_validator("max_cv_bytes", "model_context_size")
    @classmethod
    def _positive_int(cls, value: int, info: ValidationInfo) -> int:
        # The upload budget and the model context budget share one positivity check; info.field_name
        # keeps each message field-specific, so one body governs both (F260).
        if value <= 0:
            raise ValueError(
                f"{info.field_name} must be positive (R-CFG-1, R-SEC-2); got {value!r}"
            )
        return value

    @field_validator("parse_timeout_seconds")
    @classmethod
    def _positive_finite_parse_timeout(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0:
            raise ValueError(
                "parse_timeout_seconds must be finite and positive "
                f"(R-CFG-1, R-SEC-2); got {value!r}"
            )
        return value

    @field_validator("inference_timeout_seconds")
    @classmethod
    def _positive_finite_inference_timeout(cls, value: float) -> float:
        # Zero/negative would make every inference fail instantly; NaN/inf removes the hard wall so
        # a wedged server hangs the request forever (R-CFG-1, R-SEC-2), like the parse timeout.
        if not math.isfinite(value) or value <= 0:
            raise ValueError(
                "inference_timeout_seconds must be finite and positive "
                f"(R-CFG-1, R-SEC-2); got {value!r}"
            )
        return value

    @field_validator("log_level")
    @classmethod
    def _valid_level(cls, value: str) -> str:
        level = value.upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"unknown log level (ADR-0020); got {value!r}")
        return level

    @field_validator("inference_model_sha256")
    @classmethod
    def _normalize_sha(cls, value: str) -> str:
        # Windows `certutil` prints the digest UPPERCASE; ours is lowercase. Fold both (+ strip
        # stray paste whitespace) so a pasted hash can't false-mismatch a genuine model (red-team).
        normalized = value.strip().lower()
        # A SHA-256 is 64 hex chars. Empty = "no hash" (UNVERIFIED); anything else must be a real
        # digest, or a typo would be STAMPED as provenance (INV-6). ZERO_SHA256 is 64 hex, so it
        # passes. Reject a malformed value at startup rather than record a garbage provenance hash.
        if normalized and (
            len(normalized) != _SHA256_HEX_LEN
            or any(c not in "0123456789abcdef" for c in normalized)
        ):
            raise ValueError(f"inference_model_sha256 must be 64 hex chars (INV-6); got {value!r}")
        return normalized

    @field_validator("gpu_policy")
    @classmethod
    def _valid_gpu_policy(cls, value: str) -> str:
        if value not in {"auto", "cpu", "gpu"}:
            raise ValueError(f"gpu_policy must be auto|cpu|gpu (R-RUN-2); got {value!r}")
        return value

    @field_validator("inference_url")
    @classmethod
    def _inference_loopback(cls, value: str) -> str:
        if not value:
            return value
        parsed = urlparse(value)
        # The inference backend speaks HTTP. Without a scheme check, ftp://127.0.0.1:21 or
        # file://127.0.0.1/etc pass the loopback test yet are nonsense URLs that fail confusingly at
        # request time rather than at startup (re-audit).
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"inference_url must be http/https (INV-1); got {value!r}")
        try:
            port = parsed.port  # a non-numeric port ("127.0.0.1:abc") raises HERE, not at urlparse
        except ValueError as exc:
            # Without this the validator (whose whole job is to vet the URL) passed a malformed URL
            # through to httpx.Client construction, which raised an UNTYPED httpx.InvalidURL and
            # crashed the boot instead of a clean settings error (re-audit).
            raise ValueError(f"inference_url is malformed (INV-1); got {value!r}") from exc
        if parsed.hostname not in _LOOPBACK:
            raise ValueError(f"inference_url must be loopback (INV-1); got {value!r}")
        if port == 0:  # port 0 = "any port" for a bind; it is not a valid CONNECT target
            raise ValueError(f"inference_url port must be non-zero (INV-1); got {value!r}")
        return value

    @model_validator(mode="after")
    def _distinct_ports(self) -> Settings:
        # `model_port` is BOUND only when the managed llama-server runs (model_path set); it then
        # collides with the web server's `port` at bind time (the second server fails to start).
        # Catch that as a clean startup error, not a confusing late crash (R-CFG-1, R-RUN-2). With
        # no managed server model_port is never bound, so an equal value is harmless — a config
        # using the fake backend or a bring-your-own inference_url must NOT be false-rejected.
        if self.model_path and self.port == self.model_port:
            raise ValueError(f"port and model_port must differ (R-CFG-1); both are {self.port}")
        return self

    @model_validator(mode="after")
    def _managed_runtime_needs_llama_dir(self) -> Settings:
        """A managed model runtime set without its llama-server builds is half-configured.

        `model_path` is what __main__ uses to start + supervise a local llama-server; the supervisor
        then finds the executable at `llama_dir / <backend> / llama-server.exe`. With `llama_dir`
        empty that resolves to a CWD-relative `<backend>/llama-server.exe`, and the miss surfaces
        only deep inside start() -- after it has probed the port and hashed the multi-GB GGUF -- as
        a FileNotFoundError naming neither variable. Reject at startup instead (R-CFG-1, ADR-0021).

        Directional, not both-or-neither (unlike _entailment_both_or_neither): `model_path` alone
        gates the whole managed runtime, so a lone `llama_dir` starts no server and changes no
        behaviour -- it is inert config, not the silent-wrong-behaviour shape INV-4 guards against.
        """
        if self.model_path and not self.llama_dir:
            raise ValueError(
                "model_path is set but llama_dir is empty: the managed llama-server needs both "
                "(GHIRBAL_MODEL_PATH + GHIRBAL_LLAMA_DIR); set llama_dir to the directory holding "
                "the cpu/ and vulkan/ llama-server.exe builds (R-CFG-1, ADR-0021)"
            )
        return self

    @model_validator(mode="after")
    def _entailment_both_or_neither(self) -> Settings:
        """Half-configuring the grounding check is an error, never a silent no-op (ADR-0027).

        Both empty is a legitimate choice: no checker, and the check is a pure no-op. But setting
        ONE of the two states an intent to enable it, and honouring that with silence is the exact
        failure INV-4 exists to forbid: a typo in one variable name would leave the app running,
        looking healthy, scoring CVs, with the defense quietly off and nothing anywhere saying so.
        Fail at startup, where a human is watching.
        """
        if bool(self.entailment_model_path) != bool(self.entailment_tokenizer_path):
            raise ValueError(
                "entailment_model_path and entailment_tokenizer_path must be set together "
                "(ADR-0027); set both to enable the grounding check, or neither to disable it"
            )
        return self

    @property
    def db_path(self) -> Path:
        return self.data_dir / "ghirbal.db"

    @property
    def log_dir(self) -> Path:
        # Derived, not an env field — logs stay under the app-data dir, never a caller-pointed path
        # (R-CFG-1), mirroring db_path.
        return self.data_dir / "logs"

    @property
    def log_file(self) -> Path:
        return self.log_dir / "ghirbal.log"

    @property
    def allowed_hosts(self) -> list[str]:
        return list(_BROWSER_HOSTS)


def _reject_unknown_ghirbal_env(environment: Mapping[str, str]) -> None:
    """Reject mistyped GHIRBAL_* variables at the raw config edge (R-CFG-1, INV-4)."""
    accepted = {f"GHIRBAL_{name}".upper() for name in Settings.model_fields}
    unknown = sorted(
        key
        for key in environment
        if key.upper().startswith("GHIRBAL_") and key.upper() not in accepted
    )
    if not unknown:
        return
    raise ValueError(
        f"unknown GHIRBAL_ environment variable(s): {', '.join(unknown)}; "
        f"accepted names: {', '.join(sorted(accepted))} (R-CFG-1)"
    )


def load_settings() -> Settings:
    _reject_unknown_ghirbal_env(os.environ)
    return Settings()
