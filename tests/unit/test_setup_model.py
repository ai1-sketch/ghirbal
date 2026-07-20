"""The bootstrap setup script (scripts/setup_model.py) — crash-safe fetch + the data-dir SSOT.

setup_model.py is deliberately stdlib-only and standalone (bundlable, no package on sys.path), so it
MUST NOT import ghirbal. It is loaded here by file location, like the INV-2 guard test, and its
data-dir rule is PINNED against the app's (ghirbal.bootstrap.settings) so the two can never drift —
a drift would download gigabytes into a dir the app never reads (they DID diverge: "." vs ~/.local).
"""

from __future__ import annotations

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
