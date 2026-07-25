"""Reproducibly fetch + verify the Gemma 4 model and the llama.cpp builds (ADR-0021).

One command sets up everything `python -m ghirbal` needs to run the real model:
    uv run python scripts/setup_model.py
Downloads the GGUF (SHA-256 verified — a corrupt/tampered file fails loudly), and the CPU + Vulkan
llama.cpp builds, into the OS app-data dir, then prints the environment to run with. Stdlib only,
so it works on a bare machine (no extra deps). Loopback/offline after this one fetch (INV-1).

Source of truth for the pinned versions + hashes is MANIFEST below — bump it to move models.
"""

from __future__ import annotations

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

# Provenance manifest. Gemma 4 E2B is Apache-2.0 + ungated; the GGUF is content-addressed on HF, so
# its SHA-256 is stable. A mismatch here means a changed/corrupt file — treated as a hard error.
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
    # and run — the binaries execute with the user's privileges, so they get the same integrity
    # check as the model data (red-team: never run an unverified download).
    "llama_builds": {
        "cpu": "b850b461695b4c3e3811757fe20ae218bce06018a7f274c6c56485cf23adf980",
        "vulkan": "e2b63eba0fb124e51c93159540e11a861236f3701636d417b92504209a315210",
    },
}

# The entailment model that grounds each claim in its own evidence (ADR-0027). MIT-licensed, so
# AGPL-compatible. Deliberately the fp32 export, not the 339 MB int8 one that sits next to it in
# the same repo: int8 was MEASURED at 57.6% vs 89.8% on our Gulf-CV set -- it collapses to
# "neutral" for everything, which reads as a perfect injection score while false-reviewing 71% of
# real candidates. The 1.1 GB is the price of the check meaning anything. Both hashes are HF's own
# LFS oids, checked against the downloaded bytes.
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
# Derived from NLI_MANIFEST["repo"], the ONE source of the repo home — the two used to hold the same
# URL twice, so a model bump would edit one and leave the other stale (the dead-duplicate entry).
_NLI_URL = str(NLI_MANIFEST["repo"]) + "/resolve/main/{path}?download=true"
_LLAMA_URL = (
    "https://github.com/ggml-org/llama.cpp/releases/download/{v}/llama-{v}-bin-win-{b}-x64.zip"
)


def _app_data_dir() -> Path:
    # MUST match ghirbal.bootstrap.settings._default_data_dir EXACTLY: the app reads the model + DB
    # from THAT path, so a divergence downloads gigabytes into a dir the app never reads. It WAS
    # divergent: this fell back to a CWD-relative "./Ghirbal" while the app uses ~/.local/share — so
    # a bare Linux/macOS shell (no LOCALAPPDATA/XDG) set up in one place and ran from another.
    # Duplicated (not imported) to keep this script stdlib-only + standalone; a test pins the two.
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    if base:
        return Path(base) / "Ghirbal"
    return Path.home() / ".local" / "share" / "Ghirbal"


# Download tuning (F063). The 2.6 GB GGUF crosses a recruiter's home link, so the fetch must
# survive a stalled socket and a flaky line: a socket timeout (no infinite block), resume from the
# .part via an HTTP Range header, bounded retries, and progress to stderr. Module-level so a test
# can shrink them (e.g. zero the backoff) without touching the logic.
_TIMEOUT_SECONDS = 30.0  # connect+read socket timeout; a hung TCP fails fast, never blocks forever
_MAX_ATTEMPTS = 5  # resume-retries for a flaky connection before we fail clean
_RETRY_BACKOFF_SECONDS = 2.0  # brief pause between resume attempts
_PROGRESS_STEP = 25 * (1 << 20)  # emit progress at most every 25 MiB (stderr) so logs never flood
_BYTES_PER_UNIT = 1024  # 1 KiB — the step for human-readable byte sizes


class DownloadError(Exception):
    """A network/download failure surfaced as a typed, actionable message — never a raw traceback.

    Carries only the artifact name + reason (an HTTP status or a re-run hint), never the response
    body or any model/CV bytes (R-PII-1). main() prints ``str(self)`` and exits 1 (fail-closed,
    INV-4) instead of letting a URLError/OSError propagate as a stack trace at a non-technical user.
    """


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
    """Total file size for the progress bar, or None when the server declines to say.

    On a 206 the ``Content-Range: bytes A-B/T`` tail is the full size. Otherwise ``Content-Length``
    is the REMAINING bytes (the whole file on a fresh 200), so add what is already on disk. A ``*``
    total or a non-numeric header means unknown, and progress then shows a running byte count only.
    """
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

    A leftover ``.part`` (an interrupted prior download) is continued, not restarted — the 2.6 GB
    model never re-downloads from byte zero. A 416 means the partial is already >= the full size, so
    it is kept untouched for the caller's SHA check (a wrong-length file fails the hash and is
    refetched next run). A 200 answering a Range means the server ignored it, so the partial resets.
    """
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

    The written file may be a ``.part`` temp the caller then SHA-verifies, so this never claims a
    success it cannot back: a permanent HTTP error (404, a stale manifest URL) fails at once with a
    typed message, and transient errors (timeouts, resets, short reads) retry with resume up to
    ``_MAX_ATTEMPTS`` before raising ``DownloadError`` (INV-4: no silent partial, no raw traceback).
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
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
            last = exc  # timeout / connection reset / DNS / short read — all worth a resume-retry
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


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _fetch_verified(url: str, dest: Path, expected: str, label: str) -> bool:
    """Ensure ``dest`` is the file whose SHA-256 is ``expected`` — fetching if needed, fail-closed.

    A present-and-correct file is trusted. Otherwise (absent, a leftover partial, a corrupt file, or
    a stale version from an old manifest) the bytes go to a ``.part`` temp, are verified, then are
    ATOMICALLY promoted — so ``dest`` only ever exists fully-verified, and an interrupted download
    can never brick a re-run. The old code wrote ``dest`` directly, so a cut download left a partial
    that then failed the hash on every later run with no way forward.
    """
    tmp = dest.with_name(dest.name + ".part")
    if dest.exists() and _sha256(dest) == expected:
        tmp.unlink(missing_ok=True)  # sweep a stale partial from a prior crash (can be GB-scale)
        print(f"  {label} verified: sha256={expected[:12]}...")
        return True
    _download(url, tmp)
    actual = _sha256(tmp)
    if actual != expected:
        tmp.unlink(missing_ok=True)  # a bad/partial download must not poison the next run
        print(f"SHA-256 MISMATCH for {label} — expected {expected}, got {actual}", file=sys.stderr)
        return False
    tmp.replace(dest)  # atomic promote: dest appears only when fully verified
    print(f"  {label} verified: sha256={actual[:12]}...")
    return True


def _fetch_and_extract_build(llama_dir: Path, version: str, build: str, expected: str) -> bool:
    """Fetch + SHA-256-verify one llama.cpp build ZIP, then crash-safely install it. Fail-closed.

    Verify-before-run (load-bearing): the ZIP's hash is checked BEFORE it is extracted, so an
    unverified binary is never run. Extraction goes to a staging dir swapped into place atomically,
    so a cut mid-extract never leaves a half-built ``target`` the exe-exists guard skips forever.
    """
    target = llama_dir / build
    if (target / "llama-server.exe").exists():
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
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(staging)
    if target.exists():
        shutil.rmtree(target)  # a prior partial extraction — replace it wholesale
    staging.replace(target)  # atomic: target is the complete build or absent, never half-built
    zip_path.unlink(missing_ok=True)
    print(f"  llama.cpp {build} build verified + extracted: {target}")
    return True


def main() -> int:
    root = _app_data_dir()
    models = root / "models"
    model_path = models / str(MANIFEST["filename"])
    version = str(MANIFEST["llama_version"])
    # VERSIONED llama dir: a MANIFEST llama_version bump lands a NEW dir, so the builds re-fetch.
    # The old flat llama/<build> layout made a bump a silent no-op — the exe-exists guard kept stale
    # binaries forever. The app reads {GHIRBAL_LLAMA_DIR}/<build>/llama-server.exe, so the printed
    # GHIRBAL_LLAMA_DIR is this versioned dir and the app finds the right build, unchanged.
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
    except DownloadError as exc:
        # A dead link surfaces as one actionable line, never a stack trace at a non-technical user
        # (F063, INV-4). The .part on disk is kept, so a re-run resumes instead of restarting.
        print(f"\nsetup failed — {exc}", file=sys.stderr)
        return 1

    # NOTE (accepted, single-user/offline): the model gets a runtime re-hash via
    # GHIRBAL_INFERENCE_MODEL_SHA256, but the extracted llama binaries + the NLI files are
    # trust-on-first-install (no runtime re-verify). An attacker who gains write access to the
    # app-data dir AFTER setup could swap them; app-data ACLs are the mitigation. This residual is
    # recorded here: ADR-0021 covers the runtime + model provenance, not this no-re-verify accept.
    #
    # The setup->run handoff is the five GHIRBAL_* variables and nothing else. This is a
    # deliberately config-file-free local tool (12-factor style): settings.py resolves defaults <
    # GHIRBAL_* env only, with no file layer beneath env to write into — so setup hands the user
    # copy-pasteable `setx` lines (a human step), never a machine file that nothing would read. Only
    # the EXPECTED SHA is surfaced, never a "verified" flag: whether the app hashed the served bytes
    # stays an in-process fact, never a handoff value (INV-6).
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
