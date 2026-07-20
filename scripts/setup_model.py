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
import os
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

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


def _download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"  downloading {dest.name} ...")
    with urllib.request.urlopen(url) as resp, dest.open("wb") as out:  # noqa: S310 — pinned https
        while chunk := resp.read(1 << 20):
            out.write(chunk)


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
    if not _fetch_verified(str(MANIFEST["url"]), model_path, str(MANIFEST["sha256"]), "model"):
        return 1

    nli_files: dict[str, Path] = {}
    for filename, (remote, sha) in NLI_MANIFEST["files"].items():  # type: ignore[attr-defined]
        dest = models / filename
        if not _fetch_verified(_NLI_URL.format(path=remote), dest, sha, f"nli/{remote}"):
            return 1
        nli_files[remote] = dest

    for build, expected in MANIFEST["llama_builds"].items():  # type: ignore[attr-defined]
        if not _fetch_and_extract_build(llama_dir, version, build, str(expected)):
            return 1

    # NOTE (accepted, single-user/offline): the model gets a runtime re-hash via
    # GHIRBAL_INFERENCE_MODEL_SHA256, but the extracted llama binaries + the NLI files are
    # trust-on-first-install (no runtime re-verify). An attacker who gains write access to the
    # app-data dir AFTER setup could swap them; app-data ACLs are the mitigation. See ADR-0021.
    print("\nSetup complete. Run the whole product with one command:\n")
    print(f"  set GHIRBAL_MODEL_PATH={model_path}")
    print(f"  set GHIRBAL_LLAMA_DIR={llama_dir}")
    print(f"  set GHIRBAL_INFERENCE_MODEL_SHA256={MANIFEST['sha256']}")
    print(f"  set GHIRBAL_ENTAILMENT_MODEL_PATH={nli_files['onnx/model.onnx']}")
    print(f"  set GHIRBAL_ENTAILMENT_TOKENIZER_PATH={nli_files['tokenizer.json']}")
    print("  uv run python -m ghirbal")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
