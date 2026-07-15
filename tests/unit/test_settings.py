"""Settings edge validators (R-CFG-1)."""

from __future__ import annotations

from ghirbal.bootstrap.settings import Settings


def test_inference_sha_is_normalized_lower_and_stripped() -> None:
    # Windows `certutil` prints the digest UPPERCASE and a stray space/newline sneaks in on paste;
    # our sha256_file() is lowercase. Both must fold together, or the supervisor refuses a genuine
    # model as "tampered" (red-team: a self-inflicted denial of service on a correct file).
    messy = "  " + "A" * 64 + "\n"
    assert Settings(inference_model_sha256=messy).inference_model_sha256 == "a" * 64
