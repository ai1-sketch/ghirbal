"""The file-length gate caps a FILE, whatever it is called (CON-SIZE, R-CODE-5, INV-4).

The scope used to be an inclusion list of extensions, and the mutation audit showed why that is a
class and not an oversight: reverting EXTS to its pre-fix six left the whole suite green, because
the one test that NAMED the fix, ``test_html_and_css_are_inside_the_cap``, got its ``1`` from the
sibling zero-scan fail-closed rather than from the oversize .html being flagged. The assertion could
not tell the fix from its absence. Independently, a 500-line file planted at thirteen
locations/extensions was silently green at seven of them — including ``.htm`` and ``.scss``, the
alternate spellings of the two extensions that fix had just added.

So the tests below (a) assert on the printed OFFENDER LINE, never on the exit code alone, and (b)
enumerate the extension space rather than a handful of examples: every extension the repo actually
tracks, every extension the audit proved silent, and a name nobody has ever seen.
"""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_file_length.py"
_ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_file_length", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MOD = _load()


def _tracked_suffixes() -> set[str]:
    """Every extension actually in this repo — the scope the cap is claimed to cover."""
    out = subprocess.run(
        ["git", "ls-files"],  # noqa: S603, S607 — same `git` the gate scripts shell out to
        capture_output=True,
        text=True,
        check=True,
        cwd=_ROOT,
    ).stdout
    return {suffix for line in out.splitlines() if (suffix := Path(line).suffix)}


# The audit's planted set: seven of these were silently green at 500 lines under the old inclusion
# list, and they are the shapes that actually appear next — an alternate spelling of an extension
# already covered (.htm/.scss/.xhtml), a stub beside its module (.pyi), executable logic in the
# gate's own directory (.ps1/.sh), and one extension that has never existed anywhere (.zzz), which
# is what "deny by default" has to mean.
_PROVEN_SILENT = frozenset(
    {".htm", ".scss", ".xhtml", ".pyi", ".ps1", ".sh", ".md", ".zzz", ".vue", ".svelte"}
)
_CAPPED_SUFFIXES = sorted((_tracked_suffixes() | _PROVEN_SILENT) - set(_MOD.EXEMPT_EXTS))


def _only_tracked(monkeypatch: pytest.MonkeyPatch, *files: tuple[Path, Path]) -> None:
    monkeypatch.setattr(_MOD, "_tracked_files", lambda: list(files))
    monkeypatch.setattr(_MOD, "SCOPE_FLOOR", 1)  # so an exit code can only mean "offender found"


@pytest.mark.parametrize("suffix", _CAPPED_SUFFIXES)
def test_an_oversize_file_is_capped_whatever_its_extension(
    suffix: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    name = f"big{suffix}"
    oversize = tmp_path / name
    oversize.write_text("x\n" * (_MOD.MAX_LINES + 1), encoding="utf-8")
    _only_tracked(monkeypatch, (oversize, Path(name)))
    assert _MOD.main() == 1, f"{name} must be capped"
    # THE assertion the old test was missing: the guard must have flagged this FILE, not merely
    # exited 1 because it had nothing to scan.
    assert name in capsys.readouterr().out, f"{name} was not reported as an offender"


@pytest.mark.parametrize("suffix", sorted(_MOD.EXEMPT_EXTS))
def test_an_exempt_extension_is_skipped_and_carries_a_written_reason(
    suffix: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The inverse of deny-by-default: an exemption is allowed, an UNEXPLAINED one is not.
    assert _MOD.EXEMPT_EXTS[suffix].strip(), f"{suffix} is exempt with no reason written down"
    name = f"data{suffix}"
    oversize = tmp_path / name
    oversize.write_text("x\n" * (_MOD.MAX_LINES + 1), encoding="utf-8")
    scannable = tmp_path / "ok.py"
    scannable.write_text("x\n", encoding="utf-8")
    _only_tracked(monkeypatch, (oversize, Path(name)), (scannable, Path("ok.py")))
    assert _MOD.main() == 0


def test_a_binary_file_is_skipped_by_its_CONTENT_not_by_an_extension_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Deny-by-default puts every new extension inside the cap, so binaries have to be recognised as
    # binaries. Doing that by extension would re-create the inclusion list this guard just dropped.
    blob = tmp_path / "logo.unknownbinary"
    blob.write_bytes(b"\x89PNG\x00\r\n" + b"\x00\xff" * 5000)
    scannable = tmp_path / "ok.py"
    scannable.write_text("x\n", encoding="utf-8")
    assert _MOD._is_binary(blob) and not _MOD._is_binary(scannable)
    _only_tracked(monkeypatch, (blob, Path("logo.unknownbinary")), (scannable, Path("ok.py")))
    assert _MOD.main() == 0


def test_main_fails_closed_when_no_tracked_files_are_found(monkeypatch: pytest.MonkeyPatch) -> None:
    # 025: if git returns nothing AND the fs fallback finds nothing (empty index / not-a-repo edge),
    # the guard has verified NOTHING. It must fail closed (INV-4), never return 0.
    monkeypatch.setattr(_MOD, "_tracked_files", lambda: [])
    assert _MOD.main() == 1


def test_main_fails_closed_on_a_scope_that_merely_SHRANK(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Not only the empty case: `git ls-files` run from a subdirectory, or a src/ move, leaves a
    # handful of files and a confident green. The committed floor is what makes that loud.
    readme = tmp_path / "README.md"
    readme.write_text("ok\n", encoding="utf-8")
    monkeypatch.setattr(_MOD, "_tracked_files", lambda: [(readme, Path("README.md"))])
    assert _MOD.main() == 1
    monkeypatch.setattr(_MOD, "SCOPE_FLOOR", 1)
    assert _MOD.main() == 0  # ...and it was the FLOOR that fired, not the file


def test_the_excluded_dirs_are_matched_on_the_REPO_RELATIVE_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Red-team: matching EXCLUDE_DIRS against the ABSOLUTE path meant a checkout living under a dir
    # named `build`/`dist`/`.venv` matched on every file and skipped them all — a fail-OPEN.
    inside = tmp_path / "build" / "vendored.py"
    inside.parent.mkdir()
    inside.write_text("x\n" * (_MOD.MAX_LINES + 1), encoding="utf-8")
    assert _MOD._is_exempt(inside, Path("build/vendored.py"))
    assert not _MOD._is_exempt(inside, Path("src/ghirbal/vendored.py"))


def test_main_passes_on_the_real_tree() -> None:
    assert _MOD.main() == 0  # no shipped tracked file exceeds the line cap
