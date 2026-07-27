"""Reproducibly fetch + verify the Gemma 4 model and the llama.cpp builds (ADR-0021).

One command (`uv run python scripts/setup_model.py`) sets up everything `python -m ghirbal` needs.
Downloads the GGUF (SHA-256 verified — a corrupt/tampered file fails loudly) and the CPU + Vulkan
llama.cpp builds into the OS app-data dir, then prints the environment to run with. Stdlib only, so
it works on a bare machine. Loopback/offline after this one fetch (INV-1). Every failure — dead
link, full disk, unwritable folder, LOCKED file, unextractable archive — is a typed one-line
message (SetupError, INV-4). The pinned versions + hashes live in MANIFEST below, their one home.
"""

from __future__ import annotations

import errno
import hashlib
import http.client
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, BinaryIO

# Provenance manifest (Gemma 4 E2B, Apache-2.0 + ungated). A SHA mismatch = changed/corrupt = hard.
MANIFEST = {
    "model_id": "gemma-4-e2b",
    "quant": "QAT-Q4 (UD-Q4_K_XL)",
    "license": "Apache-2.0",
    "url": (
        "https://huggingface.co/unsloth/gemma-4-E2B-it-qat-GGUF/resolve/main/"
        "gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf?download=true"
    ),
    "filename": "gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf",
    "sha256": "cd4526493dccbfd6791bee8822e37e30340074d1d4d9aada52ce09afefd6a33a",
    "llama_version": "b10015",
    # CPU-first + Vulkan (auto-GPU, R-RUN-2). Each zip's SHA-256 is verified BEFORE it is extracted
    # and run: the binaries execute with the user's privileges, so they get the model's integrity
    # check too (red-team: never run an unverified download).
    "llama_builds": {
        "cpu": "b850b461695b4c3e3811757fe20ae218bce06018a7f274c6c56485cf23adf980",
        "vulkan": "e2b63eba0fb124e51c93159540e11a861236f3701636d417b92504209a315210",
    },
}

# The entailment model that grounds each claim in its own evidence (ADR-0027). MIT, so
# AGPL-compatible. Deliberately the fp32 export, not the 339 MB int8 beside it: int8 MEASURED 57.6%
# vs 89.8% on our Gulf-CV set — it collapses to "neutral", reading as a perfect injection score
# while false-reviewing 71% of real candidates. Both hashes are HF's own LFS oids.
NLI_MANIFEST = {
    "model_id": "mdeberta-v3-base-xnli",
    "license": "MIT",
    "repo": "https://huggingface.co/MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7",
    "files": {
        "mdeberta-v3-base-xnli.onnx": (
            "onnx/model.onnx",
            "e9238a33e07411eae1d1cef1d5f22e5f556717ce586c827581bb59598a45fe37",
        ),
        "mdeberta-v3-base-xnli.tokenizer.json": (
            "tokenizer.json",
            "e23095eb61ba944c7be3a5d3e8ec19e37ce7ced0daa03550bde03e83c21b3f8a",
        ),
    },
}
# Derived from NLI_MANIFEST["repo"], the ONE home: two copies meant a bump left one stale.
_NLI_URL = str(NLI_MANIFEST["repo"]) + "/resolve/main/{path}?download=true"
_LLAMA_URL = (
    "https://github.com/ggml-org/llama.cpp/releases/download/{v}/llama-{v}-bin-win-{b}-x64.zip"
)
# The ONE file the app needs from a build: both the idempotency key and the post-extract check.
_LLAMA_EXE = "llama-server.exe"


def _app_data_dir() -> Path:
    # MUST match ghirbal.bootstrap.settings._default_data_dir EXACTLY: the app reads the model + DB
    # from THAT path, so a divergence downloads gigabytes into a dir the app never reads. It WAS
    # divergent (a CWD-relative "./Ghirbal"), so a bare shell set up in one place and ran from
    # another. Duplicated to stay stdlib-only; a test pins the two together.
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    if base:
        return Path(base) / "Ghirbal"
    return Path.home() / ".local" / "share" / "Ghirbal"


# Download tuning (F063). The 2.6 GB GGUF crosses a recruiter's home link, so the fetch survives a
# stalled socket and a flaky line: socket timeout, resume from the .part via a Range header, bounded
# retries, progress to stderr. Module-level so a test can shrink them without touching the logic.
_TIMEOUT_SECONDS = 30.0  # connect+read socket timeout; a hung TCP fails fast, never blocks forever
_MAX_ATTEMPTS = 5  # resume-retries for a flaky connection before we fail clean
_RETRY_BACKOFF_SECONDS = 2.0  # brief pause between resume attempts
_PROGRESS_STEP = 25 * (1 << 20)  # emit progress at most every 25 MiB (stderr) so logs never flood
_BYTES_PER_UNIT = 1024  # 1 KiB — the step for human-readable byte sizes


class SetupError(Exception):
    """A typed, actionable failure — never a raw traceback (INV-4). Carries only the
    artifact/folder name + reason, never a body or model/CV bytes (R-PII-1)."""


class DownloadError(SetupError):
    """The NETWORK half: a dead link, or a line too unreliable to finish. Distinct from its base
    because a LOCAL failure must never read as a network one — a full disk was retried 5x, then
    told to check the internet and promised an impossible resume (red-team)."""


# Local-storage failures raise the same OSError as a socket timeout, but retrying cannot fix them.
_LOCAL_ERRNOS = frozenset(
    {errno.ENOSPC, errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOTDIR, errno.EEXIST}
)


def _local_failure(exc: OSError, dest: Path) -> SetupError | None:
    """``exc`` as a typed LOCAL-storage error, or None when it is a network error worth retrying."""
    if isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError)):
        return None  # these ARE OSErrors, but they are the line — resume-retry them
    if exc.errno not in _LOCAL_ERRNOS:
        return None
    disk_full = exc.errno == errno.ENOSPC
    reason = "there is not enough free disk space" if disk_full else "that folder is not writable"
    return SetupError(f"{dest.name}: {reason} — {dest.parent}")


def _human_bytes(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < _BYTES_PER_UNIT or unit == "GB":
            return f"{size:.1f} {unit}"
        size /= _BYTES_PER_UNIT
    return f"{size:.1f} GB"  # unreachable (the loop always returns) — satisfies the type checker


def _emit_progress(label: str, done: int, total: int | None) -> None:
    if total:
        pct = min(100, int(done * 100 / total))
        line = f"  {label}: {_human_bytes(done)} / {_human_bytes(total)} ({pct}%)"
    else:  # server sent no length — show the running total so silence never looks like a hang
        line = f"  {label}: {_human_bytes(done)}"
    print(f"\r{line}", end="", file=sys.stderr, flush=True)


def _content_total(resp: Any, already: int) -> int | None:
    """Total size for the progress bar, or None when the server declines to say — on a 206 the
    ``Content-Range`` tail is the full size, else ``Content-Length`` is what REMAINS."""
    content_range = resp.headers.get("Content-Range")
    if content_range and "/" in content_range:
        tail = content_range.rsplit("/", 1)[1].strip()
        if tail.isdigit():
            return int(tail)
    length = resp.headers.get("Content-Length")
    if length and length.isdigit():
        return already + int(length)
    return None


def _stream(resp: Any, out: BinaryIO, done: int, total: int | None, label: str) -> int:
    next_mark = done + _PROGRESS_STEP
    while chunk := resp.read(1 << 20):
        out.write(chunk)
        done += len(chunk)
        if done >= next_mark:
            _emit_progress(label, done, total)
            next_mark = done + _PROGRESS_STEP
    return done


def _attempt(url: str, dest: Path) -> None:
    """One fetch pass: resume ``dest`` from its size via a Range request, then stream + verify.
    A leftover ``.part`` is continued, never restarted (the 2.6 GB model never re-downloads from
    byte zero); 416 = it is already >= full size, so it is kept for the caller's SHA check, and a
    200 answering a Range means the server ignored it, so the partial resets."""
    resume_from = dest.stat().st_size if dest.exists() else 0
    headers = {"Range": f"bytes={resume_from}-"} if resume_from else {}
    req = urllib.request.Request(url, headers=headers)  # noqa: S310 — pinned https
    try:
        resp = urllib.request.urlopen(req, timeout=_TIMEOUT_SECONDS)  # noqa: S310 — pinned https
    except urllib.error.HTTPError as exc:
        # 416 = our .part is already >= the full size; keep it for the caller's SHA check
        if exc.code == http.HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE:
            return
        raise
    with resp:
        status = getattr(resp, "status", http.HTTPStatus.OK)
        append = resume_from > 0 and status == http.HTTPStatus.PARTIAL_CONTENT
        already = resume_from if append else 0
        total = _content_total(resp, already)
        with dest.open("ab" if append else "wb") as out:  # append a 206, truncate a full-body 200
            done = _stream(resp, out, already, total, dest.name)
    _emit_progress(dest.name, done, total)
    print("", file=sys.stderr)  # close the \r progress line with a newline


def _download(url: str, dest: Path) -> None:
    """Fetch ``url`` into ``dest`` — resume + retry a flaky link, fail clean on a dead one.
    Never claims a success it cannot back: a permanent HTTP error fails at once, transient ones
    resume-retry to ``_MAX_ATTEMPTS`` then ``DownloadError``, and a LOCAL failure (full disk,
    unwritable folder) is a ``SetupError``, never a flaky line (INV-4)."""
    try:  # a mkdir failure is LOCAL: it must not read as "check your internet connection"
        dest.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SetupError(f"cannot create {dest.parent}: {exc.strerror}") from exc
    print(f"  downloading {dest.name} ...", file=sys.stderr)
    last: Exception | None = None
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            _attempt(url, dest)
            return
        except urllib.error.HTTPError as exc:
            # a 4xx (404 etc.) is permanent — do not retry; a 5xx is transient and falls through
            if http.HTTPStatus.BAD_REQUEST <= exc.code < http.HTTPStatus.INTERNAL_SERVER_ERROR:
                raise DownloadError(
                    f"{dest.name}: the server rejected the download (HTTP {exc.code}); "
                    "check your internet connection or that the manifest URL is still valid"
                ) from exc
            last = exc  # a 5xx is transient — fall through to a resume-retry
        except (OSError, http.client.IncompleteRead) as exc:
            if isinstance(exc, OSError) and (local := _local_failure(exc, dest)) is not None:
                raise local from exc  # a full disk never becomes less full by retrying
            last = exc  # timeout / reset / DNS / short read — all worth a resume-retry
        if attempt < _MAX_ATTEMPTS:
            print(
                f"\n  {dest.name}: network error, retry {attempt}/{_MAX_ATTEMPTS - 1} "
                "(resuming where it stopped) ...",
                file=sys.stderr,
            )
            time.sleep(_RETRY_BACKOFF_SECONDS)
    raise DownloadError(
        f"{dest.name}: download failed after {_MAX_ATTEMPTS} attempts on an unreliable connection; "
        "re-run this script — it resumes from where it stopped"
    ) from last


def _locked(action: str, path: Path) -> SetupError:
    """The ONE message for a file the OS will not let us touch — typed, never a traceback (INV-4).
    Windows holds the GGUF + llama-server.exe open while the app / model server runs, so a re-run
    after a manifest bump hit read, replace and rmtree with a RAW PermissionError — AFTER a
    multi-GB download had finished and verified (red-team)."""
    return SetupError(
        f"{path.name}: cannot be {action} — close any program using it ({path.parent})"
    )


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with path.open("rb") as f:
            while chunk := f.read(1 << 20):
                h.update(chunk)
    except OSError as exc:
        raise _locked("read", path) from exc
    return h.hexdigest()


def _sweep_partials(dest: Path) -> None:
    """Drop every partial for ``dest`` (a previous manifest's, and the legacy un-digested name).
    Best-effort and SAID SO, never swallowed: a leftover ``.part`` costs disk, not correctness, so a
    locked one is reported and the completed install stands (INV-4 forbids a SILENT fallback)."""
    for stale in (*dest.parent.glob(f"{dest.name}.*.part"), dest.with_name(dest.name + ".part")):
        try:
            stale.unlink(missing_ok=True)
        except OSError:
            print(f"  note: {stale.name} could not be removed — delete it", file=sys.stderr)


def _fetch_verified(url: str, dest: Path, expected: str, label: str) -> bool:
    """Ensure ``dest`` is the file whose SHA-256 is ``expected`` — fetching if needed, fail-closed.
    A present-and-correct file is trusted; otherwise the bytes go to a ``.part`` temp, are verified,
    then ATOMICALLY promoted — so ``dest`` only ever exists fully-verified and a cut download can
    never brick a re-run (the old code wrote ``dest`` directly and failed the hash for ever)."""
    # The temp is bound to the ARTIFACT (its digest), not only the destination name: a bumped
    # manifest (the NLI files reuse fixed filenames) resumed a Range request onto a DIFFERENT
    # artifact's prefix and reported the splice as tampering (red-team). Same artifact, same temp.
    tmp = dest.with_name(f"{dest.name}.{expected[:12]}.part")
    if dest.exists() and _sha256(dest) == expected:
        _sweep_partials(dest)  # sweep stale partials from a prior crash/bump (can be GB-scale)
        print(f"  {label} verified: sha256={expected[:12]}...")
        return True
    _download(url, tmp)
    actual = _sha256(tmp)
    if actual != expected:
        tmp.unlink(missing_ok=True)  # a bad/partial download must not poison the next run
        print(f"SHA-256 MISMATCH for {label} — expected {expected}, got {actual}", file=sys.stderr)
        return False
    try:
        tmp.replace(dest)  # atomic promote: dest appears only when fully verified
    except OSError as exc:  # a running app / llama-server holds the GGUF open (WinError 32)
        raise _locked("replaced", dest) from exc
    _sweep_partials(dest)
    print(f"  {label} verified: sha256={actual[:12]}...")
    return True


def _fetch_and_extract_build(llama_dir: Path, version: str, build: str, expected: str) -> bool:
    """Fetch + SHA-256-verify one llama.cpp build ZIP, then crash-safely install it. Fail-closed.
    Verify-before-run (load-bearing): the hash is checked BEFORE extraction, so an unverified binary
    is never run. Extraction stages then swaps atomically, leaving no half-built ``target`` the
    exe-exists guard would skip for ever."""
    target = llama_dir / build
    if (target / _LLAMA_EXE).exists():
        return True  # already installed for this version
    zip_path = llama_dir / f"{build}.zip.part"  # .part: a cut zip download is retried, not kept
    staging = llama_dir / f"{build}.staging"
    # sweep stale temps from a prior crash before reusing the names
    zip_path.unlink(missing_ok=True)
    if staging.exists():
        shutil.rmtree(staging)
    _download(_LLAMA_URL.format(v=version, b=build), zip_path)
    got = _sha256(zip_path)
    if got != expected:  # never extract + run an unverified binary
        zip_path.unlink(missing_ok=True)
        print(
            f"SHA-256 MISMATCH for llama.cpp {build} — expected {expected}, got {got}",
            file=sys.stderr,
        )
        return False
    try:
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(staging)
    except (OSError, zipfile.BadZipFile) as exc:
        shutil.rmtree(staging, ignore_errors=True)
        zip_path.unlink(missing_ok=True)
        raise SetupError(
            f"llama.cpp {build}: the verified archive could not be extracted into {llama_dir} "
            f"({type(exc).__name__})"
        ) from exc
    # POST-CONDITION, checked BEFORE promoting: "verified + extracted" must mean the app can run. A
    # llama_version bump whose zip nests its binaries differently would print "Setup complete", exit
    # 0, let the app die at start — and the exe-exists guard would re-download forever (red-team).
    if not (staging / _LLAMA_EXE).exists():
        shutil.rmtree(staging, ignore_errors=True)
        zip_path.unlink(missing_ok=True)
        msg = f"llama.cpp {build}: no {_LLAMA_EXE} at the archive root — the layout changed"
        print(msg, file=sys.stderr)
        return False
    try:
        if target.exists():
            shutil.rmtree(target)  # a prior partial extraction — replace it wholesale
        staging.replace(target)  # atomic: target is the complete build or absent, never half-built
    except OSError as exc:  # a still-running llama-server.exe holds the OLD build open; leave it
        raise _locked("replaced", target) from exc
    zip_path.unlink(missing_ok=True)
    print(f"  llama.cpp {build} build verified + extracted: {target}")
    return True


def main() -> int:
    root = _app_data_dir()
    models = root / "models"
    model_path = models / str(MANIFEST["filename"])
    version = str(MANIFEST["llama_version"])
    # VERSIONED llama dir: a bump lands a NEW dir, so the builds re-fetch (the old flat
    # llama/<build> layout made a bump a silent no-op). GHIRBAL_LLAMA_DIR points at this dir.
    llama_dir = root / "llama" / version

    print(f"target: {root}")
    nli_files: dict[str, Path] = {}
    try:
        if not _fetch_verified(str(MANIFEST["url"]), model_path, str(MANIFEST["sha256"]), "model"):
            return 1
        for filename, (remote, sha) in NLI_MANIFEST["files"].items():  # type: ignore[attr-defined]
            dest = models / filename
            if not _fetch_verified(_NLI_URL.format(path=remote), dest, sha, f"nli/{remote}"):
                return 1
            nli_files[remote] = dest
        for build, expected in MANIFEST["llama_builds"].items():  # type: ignore[attr-defined]
            if not _fetch_and_extract_build(llama_dir, version, build, str(expected)):
                return 1
    except SetupError as exc:
        # EVERY typed failure — dead link, full disk, unwritable folder, LOCKED file, unextractable
        # archive — is ONE actionable line, never a stack trace at a recruiter (F063, INV-4). The
        # network .part is kept, so a re-run resumes instead of restarting.
        print(f"\nsetup failed — {exc}", file=sys.stderr)
        return 1

    # NOTE (accepted, single-user/offline): the model is re-hashed at runtime via
    # GHIRBAL_INFERENCE_MODEL_SHA256, but the llama binaries + NLI files are trust-on-first-install
    # — an attacker with write access to app-data AFTER setup could swap them; ACLs are the
    # mitigation (ADR-0021 covers runtime + model provenance, not this accept). The setup->run
    # handoff is the five GHIRBAL_* vars: settings.py has no file layer under env, so setup prints
    # `setx` lines, never a machine file nothing reads. Only the EXPECTED sha is surfaced.
    env = {
        "GHIRBAL_MODEL_PATH": str(model_path),
        "GHIRBAL_LLAMA_DIR": str(llama_dir),
        "GHIRBAL_INFERENCE_MODEL_SHA256": str(MANIFEST["sha256"]),
        "GHIRBAL_ENTAILMENT_MODEL_PATH": str(nli_files["onnx/model.onnx"]),
        "GHIRBAL_ENTAILMENT_TOKENIZER_PATH": str(nli_files["tokenizer.json"]),
    }
    print("\nSetup complete. Persist these variables, then run the product in a NEW terminal:\n")
    for name, value in env.items():
        print(f'  setx {name} "{value}"')
    print("\n  uv run python -m ghirbal")
    print(
        "\nsetx writes them to your user environment; open a NEW terminal for them to take effect. "
        "For per-session or non-Windows setup, see docs/RUNBOOK.md."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
