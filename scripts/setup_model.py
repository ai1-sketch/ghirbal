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


def main() -> int:
    root = _app_data_dir()
    model_path = root / "models" / str(MANIFEST["filename"])
    llama_dir = root / "llama"

    print(f"target: {root}")
    if not model_path.exists():
        _download(str(MANIFEST["url"]), model_path)
    actual = _sha256(model_path)
    if actual != MANIFEST["sha256"]:
        print(f"SHA-256 MISMATCH — expected {MANIFEST['sha256']}, got {actual}", file=sys.stderr)
        return 1
    print(f"  model verified: sha256={actual[:12]}...")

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
    print("  uv run python -m ghirbal")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
