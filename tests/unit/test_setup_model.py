"""The bootstrap setup script (scripts/setup_model.py) — crash-safe fetch + the data-dir SSOT.

setup_model.py is deliberately stdlib-only and standalone (bundlable, no package on sys.path), so it
MUST NOT import ghirbal. It is loaded here by file location, like the INV-2 guard test, and its
data-dir rule is PINNED against the app's (ghirbal.bootstrap.settings) so the two can never drift —
a drift would download gigabytes into a dir the app never reads (they DID diverge: "." vs ~/.local).
"""

from __future__ import annotations

import email.message
import hashlib
import importlib.util
import io
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ghirbal.bootstrap.settings import _default_data_dir

_REPO = Path(__file__).resolve().parents[2]


def _load_setup() -> Any:
    spec = importlib.util.spec_from_file_location(
        "setup_model", _REPO / "scripts" / "setup_model.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_download(content: bytes) -> Callable[[str, Path], None]:
    def _dl(_url: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)

    return _dl


# Every env shape, INCLUDING both-set (precedence must agree) and neither (the ~/.local/share
# fallback, NOT a CWD-relative "./Ghirbal"). A future dev who reorders precedence in ONE function is
# caught by the both-set case, where distinct values make the winner observable.
@pytest.mark.parametrize(
    "keys", [("LOCALAPPDATA",), ("XDG_DATA_HOME",), ("LOCALAPPDATA", "XDG_DATA_HOME"), ()]
)
def test_setup_and_app_agree_on_the_data_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, keys: tuple[str, ...]
) -> None:
    for key in ("LOCALAPPDATA", "XDG_DATA_HOME"):
        monkeypatch.delenv(key, raising=False)
    for i, key in enumerate(keys):
        monkeypatch.setenv(key, str(tmp_path / f"base{i}"))  # distinct so precedence is observable
    setup = _load_setup()
    assert setup._app_data_dir() == _default_data_dir()


def test_data_dir_treats_an_empty_env_var_as_unset_and_stays_absolute(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # "" is falsy, so BOTH functions must fall through to the absolute ~/.local/share path — never a
    # CWD-relative "./Ghirbal" (the exact old bug: `... or "."`).
    for key in ("LOCALAPPDATA", "XDG_DATA_HOME"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", "")
    setup = _load_setup()
    assert setup._app_data_dir() == _default_data_dir()
    assert setup._app_data_dir().is_absolute()


def test_fetch_verified_promotes_atomically_with_no_lingering_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _load_setup()
    good = b"real model bytes"
    sha = hashlib.sha256(good).hexdigest()
    dest = tmp_path / "sub" / "model.bin"  # a not-yet-existing parent, like the real models/ dir
    monkeypatch.setattr(setup, "_download", _fake_download(good))
    assert setup._fetch_verified("u", dest, sha, "model") is True
    assert dest.read_bytes() == good
    assert not dest.with_name(dest.name + ".part").exists()  # temp promoted, not left behind


def test_fetch_verified_rejects_a_bad_download_and_never_promotes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _load_setup()
    dest = tmp_path / "model.bin"
    monkeypatch.setattr(setup, "_download", _fake_download(b"tampered"))
    assert setup._fetch_verified("u", dest, "0" * 64, "model") is False
    assert not dest.exists()  # a mismatching file is NEVER promoted (fail-closed)
    assert not dest.with_name(
        dest.name + ".part"
    ).exists()  # partial discarded, won't poison a re-run


def test_fetch_verified_recovers_from_a_leftover_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The exact brick this fix removes: the old code wrote dest directly, so a cut download left a
    # partial that then failed the hash on every later run. Now a present-but-wrong file refetches.
    setup = _load_setup()
    good = b"the whole correct file"
    sha = hashlib.sha256(good).hexdigest()
    dest = tmp_path / "model.bin"
    dest.write_bytes(b"a truncated partial from a killed download")
    monkeypatch.setattr(setup, "_download", _fake_download(good))
    assert setup._fetch_verified("u", dest, sha, "model") is True
    assert dest.read_bytes() == good  # recovered on the next run, not bricked


def test_fetch_verified_trusts_a_present_correct_file_without_redownloading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _load_setup()
    good = b"already here and correct"
    sha = hashlib.sha256(good).hexdigest()
    dest = tmp_path / "model.bin"
    dest.write_bytes(good)

    def _boom(_url: str, _dest: Path) -> None:
        raise AssertionError("must not re-download a present, verified file")

    monkeypatch.setattr(setup, "_download", _boom)
    assert setup._fetch_verified("u", dest, sha, "model") is True


def _zip_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buf.getvalue()


def test_fetch_and_extract_build_rejects_a_hash_mismatched_zip_before_extracting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The load-bearing security branch (ADR-0021 "never extract + run an unverified binary"): a
    # wrong-hash zip is rejected BEFORE extraction, so the target build never appears. The zip is
    # WELL-FORMED, so if extraction were wrongly reached it would succeed — proving the gate fires.
    setup = _load_setup()
    monkeypatch.setattr(setup, "_download", _fake_download(_zip_bytes({"llama-server.exe": b"x"})))
    assert setup._fetch_and_extract_build(tmp_path, "b1", "cpu", "0" * 64) is False
    assert not (tmp_path / "cpu").exists()  # target never created — nothing to run
    assert not (tmp_path / "cpu.staging").exists()  # never extracted
    assert not (tmp_path / "cpu.zip.part").exists()  # mismatched zip discarded


def test_fetch_and_extract_build_installs_a_verified_zip_and_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _load_setup()
    content = _zip_bytes({"llama-server.exe": b"fake exe", "ggml.dll": b"fake dll"})
    sha = hashlib.sha256(content).hexdigest()
    monkeypatch.setattr(setup, "_download", _fake_download(content))
    assert setup._fetch_and_extract_build(tmp_path, "b1", "cpu", sha) is True
    assert (tmp_path / "cpu" / "llama-server.exe").read_bytes() == b"fake exe"
    assert (tmp_path / "cpu" / "ggml.dll").exists()  # a COMPLETE extraction (staging swapped whole)
    assert not (tmp_path / "cpu.staging").exists()  # staging promoted, not left
    assert not (tmp_path / "cpu.zip.part").exists()  # zip cleaned

    def _boom(_url: str, _dest: Path) -> None:
        raise AssertionError("a present build must not re-download")

    monkeypatch.setattr(setup, "_download", _boom)
    assert setup._fetch_and_extract_build(tmp_path, "b1", "cpu", sha) is True  # exe present -> skip


# --- F063 — hardened downloader: timeout, HTTP Range resume, bounded retries, progress, typed errs.
# The real _download runs against a scripted stand-in for urllib.request.urlopen (NO real network,
# per the brief) so the resume/retry/timeout logic is exercised, not stubbed away.


class _FakeResp:
    """A minimal http.client.HTTPResponse stand-in for what setup._attempt reads.

    Defaults to a 200 whose Content-Length is the body length, so the common "fresh full download"
    path needs no boilerplate; tests that check resume pass an explicit 206 + Content-Range.
    """

    def __init__(
        self, body: bytes, status: int = 200, headers: dict[str, str] | None = None
    ) -> None:
        self._body = body
        self._pos = 0
        self.status = status
        self.headers = headers if headers is not None else {"Content-Length": str(len(body))}

    def read(self, size: int = -1) -> bytes:
        end = len(self._body) if size is None or size < 0 else self._pos + size
        chunk = self._body[self._pos : end]
        self._pos += len(chunk)
        return chunk

    def __enter__(self) -> _FakeResp:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


class _ScriptedUrlopen:
    """Serves a queue of responses/exceptions for successive urlopen calls, recording each request.

    Records the ``timeout`` (proving F063 always passes one) and the ``Range`` header (proving a
    partial resumes rather than restarts). A step that is an exception is raised; the last step
    repeats once the queue is drained, so "always fails" is a single-element list.
    """

    def __init__(self, steps: list[object]) -> None:
        self._steps = steps
        self.calls = 0
        self.timeouts: list[float | None] = []
        self.ranges: list[str | None] = []

    def __call__(self, req: Any, timeout: float | None = None) -> Any:
        self.timeouts.append(timeout)
        self.ranges.append(req.get_header("Range"))
        step = self._steps[min(self.calls, len(self._steps) - 1)]
        self.calls += 1
        if isinstance(step, BaseException):
            raise step
        return step


def _http_error(setup: Any, code: int) -> Any:
    return setup.urllib.error.HTTPError("https://h/f", code, "err", email.message.Message(), None)


def test_download_sets_a_socket_timeout_and_writes_a_fresh_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _load_setup()
    body = b"a whole model file"
    opener = _ScriptedUrlopen([_FakeResp(body)])
    monkeypatch.setattr(setup.urllib.request, "urlopen", opener)
    dest = tmp_path / "sub" / "model.part"  # a not-yet-existing parent, like the real models/ dir
    setup._download("https://h/f", dest)
    assert dest.read_bytes() == body
    assert opener.timeouts == [setup._TIMEOUT_SECONDS]  # F063: a stalled socket can no longer block
    assert opener.ranges == [None]  # a fresh download sends no Range header


def test_download_resumes_a_partial_via_a_range_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _load_setup()
    full = b"0123456789abcdef"
    dest = tmp_path / "model.part"
    dest.write_bytes(full[:6])  # an interrupted prior download left 6 bytes on disk
    headers = {
        "Content-Range": f"bytes 6-{len(full) - 1}/{len(full)}",
        "Content-Length": str(len(full) - 6),
    }
    opener = _ScriptedUrlopen([_FakeResp(full[6:], status=206, headers=headers)])
    monkeypatch.setattr(setup.urllib.request, "urlopen", opener)
    setup._download("https://h/f", dest)
    assert dest.read_bytes() == full  # 6 kept + remainder appended — never restarted from byte zero
    assert opener.ranges == ["bytes=6-"]  # resumed from exactly the partial's size


def test_download_restarts_when_the_server_ignores_the_range_header(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _load_setup()
    full = b"the fresh full body"
    dest = tmp_path / "model.part"
    dest.write_bytes(b"stale wrong prefix")  # a partial the server refuses to honour
    opener = _ScriptedUrlopen([_FakeResp(full, status=200)])  # 200, not 206 -> Range ignored
    monkeypatch.setattr(setup.urllib.request, "urlopen", opener)
    setup._download("https://h/f", dest)
    assert dest.read_bytes() == full  # truncated + rewritten whole, not appended to stale bytes


def test_download_retries_a_transient_error_then_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _load_setup()
    body = b"eventually complete"
    opener = _ScriptedUrlopen([setup.urllib.error.URLError("connection reset"), _FakeResp(body)])
    monkeypatch.setattr(setup.urllib.request, "urlopen", opener)
    monkeypatch.setattr(setup.time, "sleep", lambda _s: None)  # no real backoff wait in the test
    dest = tmp_path / "model.part"
    setup._download("https://h/f", dest)
    assert dest.read_bytes() == body
    assert opener.calls == 2  # failed once (transient), retried, succeeded


def test_download_raises_a_typed_error_on_a_permanent_http_error_without_retrying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _load_setup()
    opener = _ScriptedUrlopen([_http_error(setup, 404)])
    monkeypatch.setattr(setup.urllib.request, "urlopen", opener)
    monkeypatch.setattr(setup.time, "sleep", lambda _s: None)
    dest = tmp_path / "model.part"
    with pytest.raises(setup.DownloadError) as caught:  # a typed message, never a raw traceback
        setup._download("https://h/f", dest)
    assert "404" in str(caught.value)
    assert opener.calls == 1  # a 4xx is permanent — never retried


def test_download_gives_up_after_max_attempts_with_a_re_run_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _load_setup()
    opener = _ScriptedUrlopen([setup.urllib.error.URLError("still down")])  # always fails
    monkeypatch.setattr(setup.urllib.request, "urlopen", opener)
    monkeypatch.setattr(setup.time, "sleep", lambda _s: None)
    dest = tmp_path / "model.part"
    with pytest.raises(setup.DownloadError) as caught:
        setup._download("https://h/f", dest)
    assert "re-run" in str(caught.value).lower()  # actionable: re-running resumes the .part
    assert opener.calls == setup._MAX_ATTEMPTS


def test_download_keeps_a_complete_partial_on_416_for_the_caller_to_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _load_setup()
    complete = b"already fully here"
    dest = tmp_path / "model.part"
    dest.write_bytes(complete)  # a .part that is already the whole file
    opener = _ScriptedUrlopen([_http_error(setup, 416)])  # Range past EOF -> 416
    monkeypatch.setattr(setup.urllib.request, "urlopen", opener)
    setup._download("https://h/f", dest)  # returns, does not raise
    assert dest.read_bytes() == complete  # left intact for the SHA check, not needlessly re-fetched
    assert opener.calls == 1


def test_download_emits_progress_to_stderr_without_any_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = _load_setup()
    monkeypatch.setattr(setup, "_PROGRESS_STEP", 4)  # tick on a tiny body instead of every 25 MiB
    opener = _ScriptedUrlopen([_FakeResp(b"twenty-byte body!!!!")])
    monkeypatch.setattr(setup.urllib.request, "urlopen", opener)
    dest = tmp_path / "model.part"
    setup._download("https://h/f", dest)
    err = capsys.readouterr().err
    assert "model.part" in err  # the artifact NAME + byte counts only — never CV content (R-PII-1)
    assert "%" in err  # a percentage, since Content-Length made the total known


# --- F075 (reverted) — main() hands off via the five GHIRBAL_* vars ONLY, and writes NO machine
# file: settings.py reads defaults < GHIRBAL_* env alone (no file layer beneath env to feed), so a
# written run-config file would be a dead write nothing reads. The handoff is human-facing
# copy-pasteable `setx` lines + the run command, INV-6 seam intact (only the EXPECTED SHA surfaced).


def _stub_fetches(setup: Any, monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.setattr(setup, "_app_data_dir", lambda: root)
    monkeypatch.setattr(setup, "_fetch_verified", lambda *_a, **_k: True)
    monkeypatch.setattr(setup, "_fetch_and_extract_build", lambda *_a, **_k: True)


def test_main_prints_the_env_handoff_and_writes_no_machine_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = _load_setup()
    _stub_fetches(setup, monkeypatch, tmp_path)
    assert setup.main() == 0
    out = capsys.readouterr().out
    # A copy-pasteable persist line for every one of the five vars, then how to run the product.
    for key in (
        "GHIRBAL_MODEL_PATH",
        "GHIRBAL_LLAMA_DIR",
        "GHIRBAL_INFERENCE_MODEL_SHA256",
        "GHIRBAL_ENTAILMENT_MODEL_PATH",
        "GHIRBAL_ENTAILMENT_TOKENIZER_PATH",
    ):
        assert f"setx {key} " in out
    assert "uv run python -m ghirbal" in out  # the run step follows the vars
    assert str(tmp_path) in out  # paths live under the data dir the app derives (the SSOT)
    assert str(setup.MANIFEST["sha256"]) in out  # the EXPECTED digest is surfaced as provenance...
    assert "verified" not in out.lower()  # ...but "verified-ness" never leaks to the user (INV-6)
    # The reverted over-reach: setup must write NO run-config file into the data dir (nothing would
    # read one), so with the fetches stubbed the data dir is left completely untouched.
    assert list(tmp_path.iterdir()) == []
