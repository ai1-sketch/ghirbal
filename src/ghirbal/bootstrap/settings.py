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
from contextlib import suppress
from pathlib import Path, PureWindowsPath
from urllib.parse import urlparse

from pydantic import Field, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from ghirbal.bootstrap import _winnet
from ghirbal.domain.limits import LOOPBACK_HOSTS, MAX_BATCH_DECODED_BYTES, MAX_CV_BYTES
from ghirbal.domain.value_objects import ZERO_SHA256

# The bind host and the browser trusted-host allow-list are the SAME loopback set. ``::1`` used to
# be accepted for binding but is absent here, so binding to it made TrustedHostMiddleware reject
# every `[::1]` request (400) and produced malformed `http://::1:PORT` URLs — accepted-then-bricked.
# 127.0.0.1 + localhost cover loopback fully, so ::1 is simply not a supported host (rejected).
_BROWSER_HOSTS = list(LOOPBACK_HOSTS)
_LOOPBACK = frozenset(LOOPBACK_HOSTS)
_MAX_PORT = 65535
_SHA256_HEX_LEN = 64  # a SHA-256 digest is 64 hex chars
_MAX_MODEL_ID_LEN = 128
# Real ranges, not sign tests — both ends MEASURED: 1e-300 clamps to a 1 ns socket timeout so every
# inference 503s in 15 ms; >= 1e7 s makes socket.settimeout raise an UNTYPED OverflowError (escaping
# the typed fail-closed contract, INV-4), and a Windows Popen.wait timeout at a multiple of 2**32 ms
# wraps to ZERO so every parse "times out" instantly.
_SECONDS_FLOOR = 0.5
_SECONDS_CEILING = 3600.0
# max_cv_bytes over the aggregate batch budget is unreachable config that also lets ONE legal CV 413
# a whole batch; under ~4 KB every upload becomes a review row. `-c 1` starts cleanly, answers
# /health 200, and truncates every prompt — ADR-0022 §9 measured 32768.
_BOUNDS = {"max_cv_bytes": (4096, MAX_BATCH_DECODED_BYTES), "model_context_size": (2048, 131072)}
# GHIRBAL_ names the APP does not own — see _reject_unknown_ghirbal_env.
_RESERVED_ENV_PREFIX = "GHIRBAL_DEV_"  # reserved for test tooling; never read by the app
_TOOLING_ENV_VARS = frozenset({"GHIRBAL_CLASSIFIER_SET"})  # tests/classifier_eval + WIZARD plan


def _default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    if base:
        return Path(base) / "Ghirbal"
    # No platform data-dir env (macOS, a stock Linux shell): a stable ABSOLUTE per-user path, never
    # a CWD-relative "." — the scorecard DB must not follow wherever the app happens to be launched
    # from (R-CFG-1: user data lives under the app-data dir, never beside the executable/CWD).
    try:
        home = Path.home()
    except RuntimeError as exc:
        # A stripped environment (a container uid with no /etc/passwd entry, a systemd unit with no
        # Environment=HOME=) makes Path.home() raise a bare RuntimeError. As a class-body default
        # that killed the module at IMPORT — before logging, and before the env layer could apply,
        # so even an explicit GHIRBAL_DATA_DIR could not recover. Now it names the escape hatch.
        raise ValueError(
            "cannot determine a default data_dir on this platform: set GHIRBAL_DATA_DIR to a "
            "local absolute directory (R-CFG-1, INV-1)"
        ) from exc
    return home / ".local" / "share" / "Ghirbal"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GHIRBAL_", extra="forbid")

    host: str = "127.0.0.1"
    port: int = 8756
    # default_FACTORY, not a computed default: a class-body call runs ONCE at import, so it could
    # disagree with _default_data_dir(), and an unresolvable home killed the IMPORT (red-team).
    data_dir: Path = Field(default_factory=_default_data_dir)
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
    # The managed server's model-LOAD wall — the FIRST wall a slow CPU box hits (a 2.6 GB Q4 GGUF
    # off a cold disk), and the one time budget with no knob at all: start() raised TimeoutError and
    # the app refused to launch (R-RUN-2).
    model_load_timeout_seconds: float = 180.0

    # Managed model runtime (ADR-0021). model_path set -> the app starts + supervises a local
    # llama-server; empty -> the fake backend (or a manually-run server via inference_url).
    model_path: str = ""  # path to the GGUF
    llama_dir: str = ""  # dir holding the cpu/ and vulkan/ llama-server.exe builds
    model_port: int = 18080  # loopback port for the managed llama-server (distinct from `port`)
    gpu_policy: str = "auto"  # auto | cpu | gpu — CPU-first, auto-offload to a GPU (R-RUN-2)
    gpu_device: str = ""  # optional device-name substring to force (e.g. "RTX") when auto mispicks
    # 32768: measured to hold the JD context + 84 CV blocks + the reasoning pass with room to spare,
    # at +170 MB of KV cache over 8192 — a rounding error on a laptop (ADR-0022 §9; _BOUNDS).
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
        # Judge the TARGET, not the spelling: a redirected/junctioned folder (routine on a
        # corporate Windows box) reads as local while resolving onto a share, and the CV database
        # would then cross SMB on every save (INV-1). Only the CHECK follows the link.
        spellings = [str(value)]
        with suppress(OSError):  # an unresolvable path is judged by its spelling alone (ceiling)
            spellings.append(str(value.expanduser().resolve()))
        # every UNC spelling: backslash, forward-slash, and the \\?\UNC form
        if any(
            PureWindowsPath(t).drive.startswith("\\\\") or t.startswith(("\\\\", "//"))
            for t in spellings
        ):
            raise ValueError(
                f"data_dir must be a local absolute path (INV-1, R-DATA-3); got {value!r}"
            )
        if not value.is_absolute():
            raise ValueError(f"data_dir must be absolute (R-CFG-1); got {value!r}")
        # The mapped-drive half the string test cannot see, once conceded as a ceiling ("mapped
        # drives need WinAPI"): one stdlib ctypes call, no dependency (H-8), microseconds — and an
        # IT-mapped H:/Z: home drive is its likeliest real spelling on a Gulf corporate box.
        if _winnet.is_remote_volume(Path(spellings[-1]).anchor):
            raise ValueError(f"data_dir is on a network drive (INV-1, R-DATA-3); got {value!r}")
        return value  # remaining ceiling: remote-AFTER-validation, and non-Windows remote mounts

    @field_validator("max_cv_bytes", "model_context_size")
    @classmethod
    def _bounded_int(cls, value: int, info: ValidationInfo) -> int:
        # One RANGE check for both budgets (see _BOUNDS); info.field_name keeps each message
        # field-specific (F260). Positivity alone blessed configs that start clean then fail 100%.
        low, high = _BOUNDS[str(info.field_name)]
        if not low <= value <= high:
            raise ValueError(
                f"{info.field_name} must be {low}..{high} (R-CFG-1, R-SEC-2); got {value!r}"
            )
        return value

    @field_validator(
        "parse_timeout_seconds", "inference_timeout_seconds", "model_load_timeout_seconds"
    )
    @classmethod
    def _bounded_seconds(cls, value: float, info: ValidationInfo) -> float:
        # One body for all three time budgets. Zero/negative/NaN/inf were already refused; so are
        # the positive values one epsilon either side of usable (see _SECONDS_FLOOR/_CEILING).
        if not math.isfinite(value) or not _SECONDS_FLOOR <= value <= _SECONDS_CEILING:
            raise ValueError(
                f"{info.field_name} must be {_SECONDS_FLOOR}..{_SECONDS_CEILING} seconds "
                f"(R-CFG-1, R-SEC-2); got {value!r}"
            )
        return value

    @field_validator("inference_model_id")
    @classmethod
    def _valid_model_id(cls, value: str) -> str:
        # Its sibling sha is validated because "a typo would be STAMPED as provenance (INV-6)";
        # the HUMAN-readable half of the same record had nothing — a stray space in a pasted `setx`
        # forges logfmt fields ("model_id=gemma grounding=True"), and 1 MB rides into every row.
        normalized = value.strip()
        if (
            not normalized
            or len(normalized) > _MAX_MODEL_ID_LEN
            or any(map(str.isspace, normalized))
        ):
            raise ValueError(
                f"inference_model_id must be 1..{_MAX_MODEL_ID_LEN} non-whitespace chars "
                f"(INV-6, R-CFG-1); got {value!r}"
            )
        return normalized

    @field_validator(
        "model_path", "llama_dir", "entailment_model_path", "entailment_tokenizer_path"
    )
    @classmethod
    def _stripped_path(cls, value: str) -> str:
        # A whitespace-only value (a `set VAR= ` line, a stray quote) is TRUTHY, so it armed the
        # managed runtime on Path(' ') and satisfied the entailment gate while meaning "unset".
        return value.strip()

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
        # Validate the URL as a WHOLE, not three fields of it. urlparse strips a LEADING space and
        # still reports hostname=127.0.0.1 while httpx does not, so " http://..." passed every check
        # and then made httpx build "%20http://.../completion" — no scheme, no host, 100% of scoring
        # 503ing at the model server. A TRAILING space was already refused: asymmetric (red-team).
        if value != value.strip():
            raise ValueError(f"inference_url must not be padded with whitespace; got {value!r}")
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
        # .hostname excludes userinfo, so credentials sailed through and rode verbatim into three
        # log lines whose comment calls them "content-free" — a password persisted in the file a
        # stuck operator is told to send (R-PII-1).
        if parsed.username or parsed.password:
            raise ValueError("inference_url must not embed credentials (R-PII-1)")
        # httpx appends "/completion" to the base URL: a query makes that "?a=b/completion" and a
        # path silently re-targets every request (red-team).
        if parsed.path not in ("", "/") or parsed.params or parsed.query or parsed.fragment:
            raise ValueError(f"inference_url must be scheme://host:port only; got {value!r}")
        if port is None:  # llama-server never runs on 80/443; an implicit port is a typo
            raise ValueError(f"inference_url must name an explicit port (INV-1); got {value!r}")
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
        # The same hazard through the OTHER inference path, left open: GET /health calls
        # backend.health(), which GETs {inference_url}/health — aimed at our OWN port that RECURSES,
        # each nested call parking an anyio worker for the full inference wall (measured: ~31 nested
        # self-requests per probe). /health is credential-exempt, so any open page can fire it.
        if self.inference_url and urlparse(self.inference_url).port == self.port:
            raise ValueError(
                f"inference_url must not point at the web port {self.port}: /health would "
                f"recurse into itself (R-CFG-1, R-SEC-2)"
            )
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
    """Reject mistyped GHIRBAL_* variables at the raw config edge (R-CFG-1, INV-4).

    Correct in mechanism, once wrong in SCOPE: it claimed the whole ``GHIRBAL_`` namespace for
    Settings fields while the project itself uses that namespace for test tooling, so a developer
    who exported the documented ``GHIRBAL_CLASSIFIER_SET`` and then started the app (this repo's own
    persisted-`setx` idiom) could not START it. ``GHIRBAL_DEV_`` is reserved for tooling the app
    never reads; _TOOLING_ENV_VARS names the pre-existing ones.
    """
    accepted = {f"GHIRBAL_{name}".upper() for name in Settings.model_fields}
    unknown = sorted(
        key
        for key in environment
        if key.upper().startswith("GHIRBAL_")
        and key.upper() not in accepted
        and not key.upper().startswith(_RESERVED_ENV_PREFIX)
        and key.upper() not in _TOOLING_ENV_VARS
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
