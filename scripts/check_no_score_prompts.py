"""Fail if any prompt asset asks the model for a score/percentage/rating (INV-2).

The model must never emit a number; scores are computed in code. This guard scans
the prompts directory for score/percentage/ranking language (English + Arabic).
The directory is resolved relative to this file (never the CWD), and undecodable
prompt files fail the check rather than being silently skipped.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PROMPTS_DIR = REPO_ROOT / "src" / "ghirbal" / "resources" / "prompts"
PATTERNS = [
    r"\bscore\b",
    r"\brat(?:e|ing)\b",
    r"\bpercentage\b",
    r"\bpercent\b",
    r"\brank\b",
    r"%",
    r"\bout of (?:100|ten|10)\b",
    r"نسبة",
    r"قيّم",
    r"تقييم",
    r"رتّب",
    r"رتب",
    r"درجة",
]
PATTERN = re.compile("|".join(PATTERNS), re.IGNORECASE)


def main() -> int:
    print(f"scanning prompts dir: {PROMPTS_DIR}")
    if not PROMPTS_DIR.exists():
        print("no prompts dir yet — nothing to check")
        return 0

    offenders: list[str] = []
    for path in sorted(PROMPTS_DIR.rglob("*")):
        if not path.is_file():
            continue
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            offenders.append(f"{path}: undecodable (not valid UTF-8) — cannot verify (fail closed)")
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if PATTERN.search(line):
                offenders.append(f"{path}:{lineno}: {line.strip()}")

    for offender in offenders:
        print(offender)
    if offenders:
        print(f"\nINV-2: {len(offenders)} prompt issue(s) — a prompt must never ask for a number.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
