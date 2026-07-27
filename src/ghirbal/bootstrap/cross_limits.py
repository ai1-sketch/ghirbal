"""Every rule that spans TWO settings, as one named, enumerable list (R-CFG-1).

A knob validated only against a predicate of its own ("positive", "1..65535", "a real digest") can
still be guaranteed-broken IN COMBINATION, and each such break was found separately: the web port
equal to the model port, an ``inference_url`` aimed at our own port so ``/health`` recurses into
itself, a managed runtime with no ``llama_dir``, half a grounding checker. Patching them one by one
leaves the next combination open, so the artifact is the LIST — a relationship that is not in it is
not enforced, and the drift test in tests/unit/test_settings.py enumerates it rather than re-typing
it, which is what makes "we added a limit and forgot its relationship" a CI failure.

Bounds live beside the relationships that use them, and a bound whose owner is another module is
IMPORTED from that module (``MAX_BATCH_DECODED_BYTES``) rather than re-typed, so it cannot drift
from what the consumer can actually do. ``Settings`` imports this module, never the reverse.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlparse

if TYPE_CHECKING:
    from ghirbal.bootstrap.settings import Settings

# Real ranges, not sign tests — both ends MEASURED: 1e-300 clamps to a 1 ns socket timeout so every
# inference 503s in 15 ms; >= 1e7 s makes socket.settimeout raise an UNTYPED OverflowError (escaping
# the typed fail-closed contract, INV-4), and a Windows Popen.wait timeout at a multiple of 2**32 ms
# wraps to ZERO so every parse "times out" instantly. Owned here because the queueing relationship
# below reads the same floor: one home, so the two can never disagree.
SECONDS_FLOOR = 0.5
SECONDS_CEILING = 3600.0

# The runaway backstop on concurrently RUNNING batch jobs (application/use_cases/batch_runner).
# Restated rather than imported: pyright strict refuses a private cross-package read, and the value
# is module-private there. tests/unit/test_settings.py pins the two EQUAL, so a change on either
# side reds CI instead of silently loosening the inequality below.
MAX_CONCURRENT_JOBS = 8


@dataclass(frozen=True)
class CrossLimit:
    """One relationship between two settings, and the failure it prevents."""

    name: str
    message: str  # what the operator is told; must name BOTH sides and the remedy
    holds: Callable[[Settings], bool]


def _distinct_ports(settings: Settings) -> bool:
    # `model_port` is BOUND only when the managed llama-server runs (model_path set); it then
    # collides with the web server's `port` at bind time and the second server fails to start. With
    # no managed server model_port is never bound, so an equal value is harmless — a config using
    # the fake backend or a bring-your-own inference_url must NOT be false-rejected.
    return not (settings.model_path and settings.port == settings.model_port)


def _inference_url_is_not_our_own_port(settings: Settings) -> bool:
    # GET /health calls backend.health(), which GETs {inference_url}/health — aimed at our OWN port
    # that RECURSES, each nested call parking an anyio worker for the full inference wall (measured:
    # ~31 nested self-requests per probe). /health is credential-exempt, so any open page fires it.
    return not (settings.inference_url and urlparse(settings.inference_url).port == settings.port)


def _managed_runtime_has_its_builds(settings: Settings) -> bool:
    # `model_path` is what __main__ uses to start + supervise a local llama-server; the supervisor
    # then finds it at `llama_dir / <backend> / llama-server.exe`. With `llama_dir` empty
    # that resolves to a CWD-relative `<backend>/llama-server.exe`, and the miss surfaces only deep
    # inside start() — after it has probed the port and hashed the multi-GB GGUF — as a
    # FileNotFoundError naming neither variable. Directional, not both-or-neither: a lone llama_dir
    # starts no server and changes no behaviour, so it is inert config, not silent wrong behaviour.
    return not (settings.model_path and not settings.llama_dir)


def _entailment_is_whole_or_absent(settings: Settings) -> bool:
    # Both empty is a legitimate choice: no checker, and the ADR-0027 check is a pure no-op. But
    # setting ONE states an intent to enable it, and honouring that with silence is the exact
    # failure INV-4 forbids — a typo in one variable name would leave the app running, looking
    # healthy, scoring CVs, with the defense quietly off and nothing anywhere saying so.
    return bool(settings.entailment_model_path) == bool(settings.entailment_tokenizer_path)


def _the_inference_wall_survives_the_queue(settings: Settings) -> bool:
    """The wall must leave each queued job a usable share of itself.

    The managed child serves ``--parallel 1`` (ADR-0022) while the batch runner admits
    MAX_CONCURRENT_JOBS at once, so N jobs SERIALISE behind one slot and the last one waits for all
    the others before its own inference starts. The reported symptom of ignoring that was a healthy
    model reported unavailable.

    CEILING, stated rather than papered over: the exact inequality is
    ``(N - 1) * T_infer < inference_timeout_seconds``, and this repo has no MEASURED ``T_infer`` to
    put in it — inventing one would be a number nobody can defend. So the assertion is the weakest
    TRUE form: after the queue has divided the wall, each job must still be left at least the
    minimum usable socket timeout. It catches the config that guarantees 100% failure (a 2 s wall
    against 8 admitted jobs) and says nothing it cannot support.
    """
    return settings.inference_timeout_seconds / MAX_CONCURRENT_JOBS >= SECONDS_FLOOR


CROSS_LIMITS: tuple[CrossLimit, ...] = (
    CrossLimit(
        "distinct_ports",
        "port and model_port must differ (R-CFG-1): the managed llama-server binds model_port",
        _distinct_ports,
    ),
    CrossLimit(
        "inference_url_is_not_our_own_port",
        "inference_url must not point at the web port: /health would recurse into itself "
        "(R-CFG-1, R-SEC-2)",
        _inference_url_is_not_our_own_port,
    ),
    CrossLimit(
        "managed_runtime_has_its_builds",
        "model_path is set but llama_dir is empty: the managed llama-server needs both "
        "(GHIRBAL_MODEL_PATH + GHIRBAL_LLAMA_DIR); set llama_dir to the directory holding the "
        "cpu/ and vulkan/ llama-server.exe builds (R-CFG-1, ADR-0021)",
        _managed_runtime_has_its_builds,
    ),
    CrossLimit(
        "entailment_is_whole_or_absent",
        "entailment_model_path and entailment_tokenizer_path must be set together (ADR-0027); "
        "set both to enable the grounding check, or neither to disable it",
        _entailment_is_whole_or_absent,
    ),
    CrossLimit(
        "the_inference_wall_survives_the_queue",
        f"inference_timeout_seconds must be at least "
        f"{MAX_CONCURRENT_JOBS * SECONDS_FLOOR}s: up to {MAX_CONCURRENT_JOBS} batch jobs share one "
        f"llama-server slot, so a shorter wall makes a healthy model report unavailable (R-CFG-1)",
        _the_inference_wall_survives_the_queue,
    ),
)


def violations(settings: Settings) -> list[str]:
    """Every relationship this configuration breaks — all of them, not the first (R-CFG-1)."""
    return [limit.message for limit in CROSS_LIMITS if not limit.holds(settings)]


def bounded_seconds(value: float, field_name: str) -> float:
    """The shared range check for every time budget (see SECONDS_FLOOR/CEILING)."""
    if not math.isfinite(value) or not SECONDS_FLOOR <= value <= SECONDS_CEILING:
        raise ValueError(
            f"{field_name} must be {SECONDS_FLOOR}..{SECONDS_CEILING} seconds "
            f"(R-CFG-1, R-SEC-2); got {value!r}"
        )
    return value
