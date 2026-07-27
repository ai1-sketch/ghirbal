"""Application.close() really releases what build_application constructed (R-ARCH-3).

Only bootstrap knows the concrete adapters, so only it can close them — close() is deliberately
NOT on the ports, and the fakes carry no lifecycle. Two levels of proof here: the shutdown path is
REAL (after close(), the sqlite connections are genuinely closed, which the port surfaces as a typed
``PersistenceError``), and — the CLASS test — it is COMPLETE: every adapter build_application
constructs that can be released IS released, derived by spying the composition module's own
namespace rather than by re-typing the list the production code keeps.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

import ghirbal.__main__ as entry
from ghirbal.adapters.outbound.entailment.onnx import OnnxEntailmentChecker
from ghirbal.adapters.outbound.persistence.sqlite_repo import SqliteScorecardRepository
from ghirbal.adapters.outbound.persistence.sqlite_rubric_store import SqliteRubricStore
from ghirbal.bootstrap import composition
from ghirbal.bootstrap.composition import build_application
from ghirbal.bootstrap.launch_plan import LaunchPlan
from ghirbal.bootstrap.runtime_facts import PortOwnership, RuntimeFacts
from ghirbal.bootstrap.settings import Settings
from ghirbal.domain.errors import PersistenceError

_PINNED_SHA = "cd4526493dccbfd6791bee8822e37e30340074d1d4d9aada52ce09afefd6a33a"


def test_close_really_closes_both_sqlite_stores(tmp_path: Path) -> None:
    # No inference_url -> the fake backend, which holds no resources: the closables are exactly
    # the two stores, in construction order (repo first — serialized opens, migration safety).
    application = build_application(Settings(data_dir=tmp_path))
    repo, rubric_store = application.closables
    assert isinstance(repo, SqliteScorecardRepository)
    assert isinstance(rubric_store, SqliteRubricStore)

    application.close()

    # A get() on the closed connection raises sqlite3.ProgrammingError internally; the port wraps it
    # as a typed PersistenceError (R-ARCH-2) — proof the connection is closed for real, not dropped.
    with pytest.raises(PersistenceError):
        repo.get("any-id")
    with pytest.raises(PersistenceError):
        rubric_store.get("any-version")


def test_one_failing_close_neither_abandons_siblings_nor_is_silenced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Red-team: close() walks in reverse, so a raising FIRST-closed closable (the rubric store)
    # once aborted the walk and left the repo open. Best-effort now: every closable is attempted,
    # and the first failure re-raises AFTER the walk — attempted-everything, silenced-nothing
    # (INV-4).
    application = build_application(Settings(data_dir=tmp_path))
    repo, rubric_store = application.closables
    assert isinstance(repo, SqliteScorecardRepository)  # narrow the Closeable protocol
    assert isinstance(rubric_store, SqliteRubricStore)

    boom = sqlite3.OperationalError("disk I/O error")

    def raising_close() -> None:
        raise boom

    monkeypatch.setattr(rubric_store, "close", raising_close)
    with pytest.raises(sqlite3.OperationalError):
        application.close()  # the failure is re-raised, never swallowed

    with pytest.raises(PersistenceError):  # ...but the sibling repo STILL got closed (port-wrapped)
        repo.get("any-id")


# --- CLASS TEST (C23): ownership completeness ----------------------------------------------------


def _concrete_adapters() -> dict[str, type]:
    """Every concrete adapter class the composition root can construct — read off the module.

    DERIVED, so a new adapter joins this test the moment it is imported into composition. The old
    test named `repo, rubric_store = application.closables`, which PINNED the incompleteness: it
    passed while the 1.1 GB entailment session was constructed and never released, and it would
    have kept passing for the fourth resource too.
    """
    return {
        name: obj
        for name, obj in vars(composition).items()
        if isinstance(obj, type) and obj.__module__.startswith("ghirbal.adapters.")
    }


def _spy(real: type, constructed: list[str], closed: list[str]) -> type:
    """A stand-in that records construction, and exposes close() IFF the real adapter does.

    Mirroring the real class is what keeps the assertion honest: a spy that always had close()
    would demand registration for adapters that hold nothing, and one that never had it would prove
    nothing at all. It never runs the real __init__ — one of these would load a 1.1 GB ONNX session.
    """
    namespace: dict[str, object] = {
        "__init__": lambda _self, *_a, **_k: constructed.append(real.__name__)
    }
    if hasattr(real, "close"):
        namespace["close"] = lambda _self: closed.append(real.__name__)
    return type(f"Spy{real.__name__}", (), namespace)


def test_every_constructed_adapter_that_can_be_released_is_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The membership criterion used to be "is named in a hand-written union in bootstrap", which is
    # why the entailment session was constructed at a point where the partial-construction cleanup
    # was STRUCTURALLY incapable of reaching it (red-team R306). It is now "the object has a
    # close()", asked at construction — and this test asserts the two sets are equal, so the day a
    # fourth resource-holding adapter is wired in without a registration, CI reds.
    real_classes = _concrete_adapters()
    assert len(real_classes) >= 8, "the spy set must cover the adapters composition imports"
    constructed: list[str] = []
    closed: list[str] = []
    for name, real in real_classes.items():
        monkeypatch.setattr(composition, name, _spy(real, constructed, closed))

    application = build_application(
        Settings(
            data_dir=tmp_path,
            inference_url="http://127.0.0.1:18080",  # exercise the real-backend branch
            entailment_model_path=str(tmp_path / "m.onnx"),  # ...and the entailment branch
            entailment_tokenizer_path=str(tmp_path / "t.json"),
        )
    )
    application.close()

    releasable = [name for name in constructed if hasattr(real_classes[name], "close")]
    assert releasable, "no releasable adapter was constructed — the test proves nothing"
    assert closed == list(reversed(releasable))  # everything, once, last-opened-first-closed


def test_a_partial_construction_releases_what_already_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The other half of ownership: a raise mid-construction must not leak the file handles already
    # open. Registration now happens AT construction, so the cleanup walk can reach every resource
    # built before the failure — not only the ones built after the first append.
    real_classes = _concrete_adapters()
    constructed: list[str] = []
    closed: list[str] = []
    for name, real in real_classes.items():
        monkeypatch.setattr(composition, name, _spy(real, constructed, closed))

    def _boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("migration failed")

    monkeypatch.setattr(composition, "SqliteRubricStore", _boom)
    with pytest.raises(RuntimeError, match="migration failed"):
        build_application(Settings(data_dir=tmp_path, inference_url="http://127.0.0.1:18080"))
    assert closed  # the backend + repo opened before the failure were released, not leaked
    assert closed == list(reversed([n for n in constructed if hasattr(real_classes[n], "close")]))


# --- KNOWN, TESTED boundaries: the two resources close() still cannot release --------------------


def test_the_entailment_session_has_nothing_to_release_yet() -> None:
    # HONEST BOUNDARY, not an omission: composition registers the checker like every sibling, but
    # OnnxEntailmentChecker exposes no close(), so its ~1.1 GB ort.InferenceSession and native
    # threads are released by process exit. Giving it one is an adapters/ change. This pin exists so
    # the gap is a fact CI knows rather than a comment: when it reds, `_register(entailment)` is
    # ALREADY in place and the only action is to delete this test.
    assert not hasattr(OnnxEntailmentChecker, "close")


def test_close_cannot_quiesce_an_in_flight_batch(tmp_path: Path) -> None:
    # The second boundary (red-team R232/R236, PROVEN): an in-flight batch runs on daemon threads
    # that keep draining the queue after these adapters shut, so the job lands on terminal status
    # "done" with failure=None — a false success INV-4 forbids. The runner is constructed as a LOCAL
    # inside adapters/inbound/http/app.py, captured only by route closures, so composition cannot
    # reach it without changing create_app's signature. Pinned rather than claimed closed; when the
    # runner IS registered here, this test reds and should be deleted with it.
    application = build_application(Settings(data_dir=tmp_path))
    assert not any(hasattr(closable, "shutdown") for closable in application.closables)
    application.close()


# --- the entry point: what main() hands to composition, and to uvicorn ---------------------------


@pytest.fixture
def _isolate_root_logging() -> Iterator[None]:
    root = logging.getLogger()
    saved, level, raises = root.handlers[:], root.level, logging.raiseExceptions
    try:
        yield
    finally:
        for handler in root.handlers[:]:
            if handler not in saved:
                handler.close()  # a RotatingFileHandler holds the file open under tmp_path
        root.handlers[:] = saved
        root.setLevel(level)
        logging.raiseExceptions = raises


class _FakeSupervisor:
    """A supervisor that measured everything — with no child, no port and no socket (HERMETIC)."""

    def __init__(self, base_url: str = "http://127.0.0.1:18080") -> None:
        self.base_url = base_url
        self.model_sha256 = _PINNED_SHA
        self.stopped = False

    def start(self) -> RuntimeFacts:
        return self.runtime_facts()

    def runtime_facts(self) -> RuntimeFacts:
        return RuntimeFacts(
            hashed=True,
            model_sha256=_PINNED_SHA,
            llama_build="b10015",
            api_key="tok123",
            launch_plan=LaunchPlan("cpu", 0, None),
            port_ownership=PortOwnership.PROVEN,
        )

    def stop(self) -> None:
        self.stopped = True


class _FakeApplication:
    api = object()

    def close(self) -> None:
        return None


def _drive_main(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, supervisor: _FakeSupervisor
) -> dict[str, object]:
    """Run main() end to end with every I/O edge replaced, recording what it handed each one."""
    seen: dict[str, object] = {}

    def _build(settings: Settings, **kwargs: object) -> _FakeApplication:
        seen["settings"] = settings
        seen.update(kwargs)
        return _FakeApplication()

    monkeypatch.setattr(
        entry,
        "load_settings",
        lambda: Settings(data_dir=tmp_path, model_path="m.gguf", llama_dir="d"),
    )
    monkeypatch.setattr(entry, "_supervisor", lambda _settings: supervisor)
    monkeypatch.setattr(entry, "build_application", _build)
    monkeypatch.setattr(entry.uvicorn, "run", lambda _api, **kwargs: seen.update(uvicorn=kwargs))
    entry.main()
    return seen


def test_main_hands_composition_the_supervisors_MEASURED_facts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, _isolate_root_logging: None
) -> None:
    # The whole in-process provenance seam. Deleting runtime=/llama_build=/api_key= from the
    # build_application call left the suite green (mutation audit P45): every test that touches
    # main() monkeypatches build_application away and none inspects its arguments.
    supervisor = _FakeSupervisor()
    seen = _drive_main(monkeypatch, tmp_path, supervisor)

    runtime = seen["runtime"]
    assert isinstance(runtime, RuntimeFacts)
    assert runtime.hashed and runtime.model_sha256 == _PINNED_SHA
    assert runtime.llama_build == "b10015" and runtime.api_key == "tok123"
    assert runtime.launch_plan == LaunchPlan("cpu", 0, None)
    assert runtime.port_ownership is PortOwnership.PROVEN
    settings = seen["settings"]
    assert isinstance(settings, Settings)
    assert settings.inference_url == supervisor.base_url  # the managed URL replaced any config one
    assert settings.inference_model_sha256 == _PINNED_SHA
    assert supervisor.stopped  # ...and the finally block reaped the child (R-RUN-2)


def test_the_managed_url_is_RE_VALIDATED_not_copied_past_the_loopback_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, _isolate_root_logging: None
) -> None:
    # This is the ONE write to the ONE field that carries INV-1, and model_copy skips every
    # validator. The fix's own comment called it "an invariant hole with nothing in CI to catch the
    # next edit" — literally still true afterwards: no test mentioned model_copy (mutation P41).
    with pytest.raises(ValidationError, match="loopback"):
        _drive_main(monkeypatch, tmp_path, _FakeSupervisor("http://10.0.0.5:18080"))


def test_uvicorn_is_run_without_proxy_headers_or_a_server_banner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, _isolate_root_logging: None
) -> None:
    # No proxy sits in front of a loopback bind, so no forwarded header may ever be believed —
    # uvicorn defaults proxy_headers=True and trusts 127.0.0.1, which is EVERY client here, so any
    # local process could set scope["client"]/["scheme"] (INV-1, R-SEC-1). Zero tests in the whole
    # tree mentioned either flag, so restoring uvicorn's defaults was a green mutation (P40).
    kwargs = _drive_main(monkeypatch, tmp_path, _FakeSupervisor())["uvicorn"]
    assert isinstance(kwargs, dict)
    assert kwargs["proxy_headers"] is False
    assert kwargs["server_header"] is False  # ...and stop advertising the version on every response
    assert kwargs["log_config"] is None  # uvicorn must not clobber the ADR-0020 sink


def test_the_operator_knobs_reach_the_supervisor(monkeypatch: pytest.MonkeyPatch) -> None:
    # A knob nothing wires is a knob that silently does nothing: GHIRBAL_MODEL_LOAD_TIMEOUT_SECONDS
    # proved the FIELD existed and defaulted to 180.0, while nothing proved _supervisor() reads it
    # (mutation P44). min_gpu_free_mib is here for the same reason — it was refused by the env
    # rejector until this wave, so nothing has ever carried it to the supervisor.
    captured: dict[str, object] = {}
    monkeypatch.setattr(entry, "LlamaServerSupervisor", lambda **kwargs: captured.update(kwargs))
    entry._supervisor(
        Settings(
            model_path="m.gguf",
            llama_dir="d",
            model_load_timeout_seconds=600.0,
            min_gpu_free_mib=8192,
            model_context_size=32768,
        )
    )
    assert captured["health_timeout"] == 600.0
    assert captured["min_gpu_free_mib"] == 8192
    assert captured["context_size"] == 32768
