"""setup_model's failure TAXONOMY: every failure typed, actionable, and honestly named.

Split from test_setup_model.py (CON-SIZE): that file pins the happy path + the F063 downloader
mechanics; this one pins what happens when the world says no. The harness is imported from it
rather than duplicated — there is one way to load the script under test.
"""

from __future__ import annotations

import errno
import hashlib
from pathlib import Path

import pytest
from test_setup_model import _fake_download, _load_setup, _zip_bytes

from ghirbal.bootstrap.composition import _model_quantization
from ghirbal.bootstrap.runtime_facts import RuntimeFacts

# --- Red-team: the failure TAXONOMY. Every local failure was reported as a network one (after five
# pointless retries and a false "it resumes" promise), or escaped as a raw Windows traceback at a
# non-technical recruiter — the exact thing SetupError's docstring promises never happens.


def test_a_full_disk_fails_at_once_and_is_never_called_a_network_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _load_setup()
    calls: list[int] = []

    def _no_space(_url: str, _dest: Path) -> None:
        calls.append(1)
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(setup, "_attempt", _no_space)
    monkeypatch.setattr(setup.time, "sleep", lambda _s: None)
    with pytest.raises(setup.SetupError) as caught:
        setup._download("https://h/f", tmp_path / "model.gguf.part")
    assert not isinstance(caught.value, setup.DownloadError)  # NOT "check your connection"
    assert "disk space" in str(caught.value)
    assert calls == [1]  # a full disk never becomes less full by retrying five times


def test_an_unwritable_destination_fails_at_once_with_a_typed_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _load_setup()

    def _denied(_url: str, _dest: Path) -> None:
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(setup, "_attempt", _denied)
    monkeypatch.setattr(setup.time, "sleep", lambda _s: None)
    with pytest.raises(setup.SetupError) as caught:
        setup._download("https://h/f", tmp_path / "model.gguf.part")
    assert "not writable" in str(caught.value)


def test_an_uncreatable_data_dir_is_typed_not_a_raw_traceback(tmp_path: Path) -> None:
    # The stand-in for a locked-down / redirected %LOCALAPPDATA%: the parent is a FILE, so mkdir
    # raises before any network call. It used to escape main() as a WinError 183 stack trace.
    setup = _load_setup()
    blocker = tmp_path / "models"
    blocker.write_text("not a directory", encoding="utf-8")
    with pytest.raises(setup.SetupError) as caught:
        setup._download("https://h/f", blocker / "model.gguf.part")
    assert str(blocker) in str(caught.value)


def test_main_reports_a_local_failure_as_one_line_and_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = _load_setup()
    monkeypatch.setattr(setup, "_app_data_dir", lambda: tmp_path)

    def _boom(*_a: object, **_k: object) -> bool:
        raise setup.SetupError("model.gguf: there is not enough free disk space — /somewhere")

    monkeypatch.setattr(setup, "_fetch_verified", _boom)
    assert setup.main() == 1  # fail closed (INV-4)
    err = capsys.readouterr().err
    assert "setup failed" in err and "disk space" in err
    assert "Traceback" not in err


def test_a_corrupt_archive_is_typed_not_a_raw_badzipfile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An artifact that matches its pinned SHA but is not a valid ZIP (a truncated/renamed release
    # asset): zipfile.BadZipFile used to escape _fetch_and_extract_build with no handler at all.
    setup = _load_setup()
    payload = b"PK-not-really-a-zip"
    sha = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(setup, "_download", _fake_download(payload))
    with pytest.raises(setup.SetupError) as caught:
        setup._fetch_and_extract_build(tmp_path, "b1", "cpu", sha)
    assert "cpu" in str(caught.value)
    assert not (tmp_path / "cpu").exists() and not (tmp_path / "cpu.staging").exists()


def test_a_build_without_the_server_exe_is_refused_before_it_is_promoted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A llama_version bump whose win-x64 zip nests its binaries differently used to print
    # "verified + extracted", exit 0, and leave the app to die at start on a missing file — while
    # the exe-exists idempotency guard re-downloaded the ~100 MB zip on every re-run, forever.
    setup = _load_setup()
    content = _zip_bytes({"README.txt": b"the layout moved"})
    sha = hashlib.sha256(content).hexdigest()
    monkeypatch.setattr(setup, "_download", _fake_download(content))
    assert setup._fetch_and_extract_build(tmp_path, "b1", "cpu", sha) is False
    assert not (tmp_path / "cpu").exists()  # never promoted: "extracted" must mean "runnable"
    assert not (tmp_path / "cpu.staging").exists()


def test_fetch_verified_never_resumes_another_artifacts_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Red-team: the temp was named only after the DESTINATION, and the NLI destinations carry no
    # version — so a manifest bump resumed a Range request on top of the previous artifact's bytes,
    # spliced the two, and reported the result as "SHA-256 MISMATCH", i.e. as tampering.
    setup = _load_setup()
    good = b"the NEW artifact's bytes"
    sha = hashlib.sha256(good).hexdigest()
    dest = tmp_path / "mdeberta-v3-base-xnli.onnx"
    stale = dest.with_name(dest.name + ".part")  # what the old naming left for the OLD artifact
    stale.write_bytes(b"OLD-MODEL-v1-partial-bytes")
    seen: list[Path] = []

    def _dl(_url: str, target: Path) -> None:
        seen.append(target)
        assert not target.exists(), "resumed a DIFFERENT artifact's partial"
        target.write_bytes(good)

    monkeypatch.setattr(setup, "_download", _dl)
    assert setup._fetch_verified("u", dest, sha, "nli/model") is True
    assert seen == [dest.with_name(f"{dest.name}.{sha[:12]}.part")]  # temp bound to the digest
    assert not stale.exists()  # and the orphan is swept, so the dir never fills with GB of partials


# --- Red-team on the fix: the typed-failure guard covered DOWNLOAD and EXTRACT but not the two
# PROMOTE paths, so a raw Windows traceback still escaped at the worst possible moment — after a
# multi-GB download had finished AND verified. The realistic trigger is a re-run after a manifest
# bump while the app or a supervised llama-server still holds the GGUF / the exe open (WinError 32).
# The lock is simulated, not real, so the cases run identically on the Linux CI leg.


def test_a_locked_destination_is_typed_not_a_raw_permissionerror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _load_setup()
    payload = b"the fully verified model bytes"
    sha = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(setup, "_download", _fake_download(payload))

    def _locked(_self: Path, _target: Path) -> None:
        raise PermissionError(errno.EACCES, "The process cannot access the file")

    monkeypatch.setattr(Path, "replace", _locked)
    with pytest.raises(setup.SetupError) as caught:
        setup._fetch_verified("https://h/f", tmp_path / "model.gguf", sha, "model")
    assert "model.gguf" in str(caught.value)
    assert "close any program" in str(caught.value)  # actionable, not an errno (INV-4)


def test_an_unreadable_existing_artifact_is_typed_not_a_raw_permissionerror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The FIRST thing _fetch_verified does on a re-run is hash what is already there; a locked GGUF
    # made that a raw traceback before a single byte was fetched.
    setup = _load_setup()
    dest = tmp_path / "model.gguf"
    dest.write_bytes(b"an already-installed model the app has open")

    def _denied(_self: Path, *_a: object, **_k: object) -> None:
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(Path, "open", _denied)
    with pytest.raises(setup.SetupError) as caught:
        setup._fetch_verified("https://h/f", dest, "0" * 64, "model")
    assert "cannot be read" in str(caught.value)


def test_a_locked_llama_build_target_is_typed_not_a_raw_permissionerror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _load_setup()
    content = _zip_bytes({"llama-server.exe": b"the new build"})
    sha = hashlib.sha256(content).hexdigest()
    monkeypatch.setattr(setup, "_download", _fake_download(content))
    target = tmp_path / "cpu"  # a PREVIOUS build, still running, so it cannot be swept
    target.mkdir()
    (target / "stale.txt").write_bytes(b"the old build")

    def _locked(_path: object, *_a: object, **_k: object) -> None:
        raise PermissionError(errno.EACCES, "used by another process")

    monkeypatch.setattr(setup.shutil, "rmtree", _locked)
    with pytest.raises(setup.SetupError) as caught:
        setup._fetch_and_extract_build(tmp_path, "b1", "cpu", sha)
    assert "cpu" in str(caught.value) and "close any program" in str(caught.value)
    assert (target / "stale.txt").exists()  # the working build is left exactly as it was


def test_the_pinned_quantization_string_matches_what_the_app_stamps() -> None:
    # SSOT ratchet: MANIFEST["quant"] is read by nothing, while composition.py keeps its OWN
    # sha->facts map. A maintainer bumping the model edits the manifest (whose comment says it is
    # the source of truth) and the live map silently starts stamping "unknown" — losing an INV-6
    # provenance field with a green suite. Asserted through the function the app actually calls, so
    # an internal rename of the map cannot quietly unlink the two copies again.
    setup = _load_setup()
    # The label is a fact about MEASURED bytes now, so ask it the way the app does: as the digest
    # the supervisor took off the file it served (composition._model_quantization).
    measured = RuntimeFacts(hashed=True, model_sha256=str(setup.MANIFEST["sha256"]))
    assert _model_quantization(measured) == setup.MANIFEST["quant"]
