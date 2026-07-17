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
_NLI_URL = (
    "https://huggingface.co/MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7/"
    "resolve/main/{path}?download=true"
)
_LLAMA_URL = (
    "https://github.com/ggml-org/llama.cpp/releases/download/{v}/llama-{v}-bin-win-{b}-x64.zip"
)


def _app_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME") or "."
    return Path(base) / "Ghirbal"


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
    """Download (unless present) and hard-verify. A bad file is an error, never a warning."""
    if not dest.exists():
        _download(url, dest)
    actual = _sha256(dest)
    if actual != expected:
        print(f"SHA-256 MISMATCH for {label} — expected {expected}, got {actual}", file=sys.stderr)
        return False
    print(f"  {label} verified: sha256={actual[:12]}...")
    return True


def main() -> int:
    root = _app_data_dir()
    models = root / "models"
    model_path = models / str(MANIFEST["filename"])
    llama_dir = root / "llama"

    print(f"target: {root}")
    if not _fetch_verified(str(MANIFEST["url"]), model_path, str(MANIFEST["sha256"]), "model"):
        return 1

    nli_files: dict[str, Path] = {}
    for filename, (remote, sha) in NLI_MANIFEST["files"].items():  # type: ignore[attr-defined]
        dest = models / filename
        if not _fetch_verified(_NLI_URL.format(path=remote), dest, sha, f"nli/{remote}"):
            return 1
        nli_files[remote] = dest

    version = str(MANIFEST["llama_version"])
    for build, expected in MANIFEST["llama_builds"].items():
        target = llama_dir / build
        if (target / "llama-server.exe").exists():
            continue
        zip_path = llama_dir / f"{build}.zip"
        _download(_LLAMA_URL.format(v=version, b=build), zip_path)
        got = _sha256(zip_path)
        if got != expected:  # never extract + run an unverified binary
            print(
                f"SHA-256 MISMATCH for llama.cpp {build} — expected {expected}, got {got}",
                file=sys.stderr,
            )
            return 1
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(target)
        zip_path.unlink()
        print(f"  llama.cpp {build} build verified + extracted: {target}")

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
