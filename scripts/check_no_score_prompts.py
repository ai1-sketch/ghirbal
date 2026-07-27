"""Fail if any prompt asset asks the model for a score/percentage/rating (INV-2).

The model must never emit a number; scores are computed in code. This guard scans the prompts
directory for score/percentage/ranking language (English + Arabic). The directory is resolved
relative to this file (never the CWD), and undecodable prompt files fail the check rather than
being silently skipped.

Matching runs over the PRODUCT'S OWN normalisation (``untrusted_text.matching_variants``), not over
raw bytes. Matching raw was the bug: MEASURED, a single tatweel wedged inside نسـبة, a ZWJ inside
تقييم, harakat inside نِسْبة, and the Arabic ٪ / fullwidth ％ percent signs all walked past a guard
whose own repo already normalised those spellings to the identical word. A guard that re-implements
matching drifts from the product it guards; consuming the SSOT means a normalisation improvement
lands here for free and the two can never disagree. Variants are ADDITIVE (raw is matched too), so
a twin can only add recall. A line the domain REFUSES to normalise (an NFKC expansion bomb, INV-9)
is reported rather than skipped — fail closed, never a silent pass (INV-4).

This is a LEXICAL BACKSTOP, not the primary INV-2 defense. The invariant is held STRUCTURALLY by the
scoring grammar (``build_grammar`` emits only verdict + block-id literals, no numeric terminal, so a
number is underivable by the model) and by ``compute_coverage`` computing the % in code. A lexical
miss here cannot by itself produce a numeric score; it only fails to warn a developer who writes a
score-requesting prompt. Recall matters (catch it early) but a gap is defence-in-depth slack.

SCOPE ASSUMPTION (unenforced): only ``resources/prompts/`` is scanned, so the guard is sound only
while EVERY model-facing instruction string lives there. An inline prompt f-string built in code, or
an asset outside this dir, is scanned zero times and stays green. Verified complete today (all four
model prompts load from here; code adds only structural fences); a prompt built elsewhere needs its
own check. The asset COUNT is ratcheted below, so a deleted or moved prompt is loud.

English terms match the STEM with its inflections (plurals, -ed, -ing), not one exact form, so a
``\\b``-anchored singular can't let "scores"/"scoring"/"percentages" slip past. Arabic terms are
substrings (no ``\\w`` word break), so a prefixed form (النسبة، بنسبة) is already covered.

KNOWN gaps — a pattern broad enough to reach them would false-flag an innocent word, and a noisy
guard gets ignored, so they are documented not guessed (ADR-0025 precision-first; the grammar
backstops them all):
- unvocalised "قيم" (evaluate) collides with "قيم" = values; plural "نسب" with "نَسَب" (lineage);
  "ترتيب" (ranking) with "ترتيب" (arrangement); "علامة" (mark) with "إعلامات" (media).
- the Arabic "out of N" idiom "من ١٠" has NO clean pattern — "من" is a general preposition ("من ١٠
  سنوات" = of 10 years), unlike the English "out of N" that IS caught. English
  "evaluate"/"assess"/"points"/"weight" are also left out: judging words, not number-asks.
- the ARABIC forms of the direct number-asks below ("كم عدد", "عدد", "احتمال") are left out for the
  same homograph reason — "عدد" (count) is ordinary prose ("عدد المتطلبات" = the requirements' count
  appears in safe instructions), so a pattern wide enough to catch the ask would trip on the prose.
A prompt CAN violate INV-2 without saying score/rate/rank — "Return a number between 0 and 100",
"Report your confidence as a decimal" — so the direct number-asks are matched too (red-team).
Conversely the bare Arabic substrings over-match harmlessly (our own files only): "رتب" hits inside
"مرتب" (salary), "درج(?:ة|ات)" inside "مدرجات" (tiers) — a false CI trip a dev reworks.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # scripts/ is not a package (see _gate)

from _gate import report  # noqa: E402

# The product's normalisation SSOT. An ImportError here is a LOUD failure on purpose: the guard
# refuses to fall back to raw matching it has already measured to be evadable (INV-4). Run it the
# way CI and the hooks do — `uv run --locked python scripts/check_no_score_prompts.py`.
from ghirbal.domain.untrusted_text import matching_variants  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
PROMPTS_DIR = REPO_ROOT / "src" / "ghirbal" / "resources" / "prompts"
SCOPE_FLOOR = 4  # the four shipped model prompts (measured 2026-07-26); a deleted asset is loud

# Every percent sign that survives NFKC as its own codepoint. The ASCII one alone was the bug: ٪
# (Arabic) and ‰ are ordinary in a Gulf-market prompt, while the fullwidth/small forms fold
# to `%` in the normalisation above and need no row here. tests/unit/test_check_no_score_prompts.py
# derives this set from unicodedata and fails if a future Unicode adds one — the set is not a guess.
_PERCENT_SIGNS = "%؉؊٪‰‱"

PATTERNS = [
    # English — stem + inflections (the \b-anchored singulars missed every plural/-ed/-ing form).
    # Explicit suffix lists beat a bare \w*: \bscor\w* would flag "scorecard" (our type), \brat\w*
    # "rationale" (a judging word). Precision-first — a false CI trip blocks a legit prompt.
    r"\bscor(?:e|es|ed|ing)\b",  # score, scores, scored, scoring
    r"\brat(?:e|es|ed|ing|ings)\b",  # rate, rates, rated, rating, ratings
    r"\brank(?:s|ed|ing)?\b",  # rank, ranks, ranked, ranking
    r"\bgrad(?:e|es|ed|ing)\b",  # grade, grades, graded, grading (not upgrade/graduate)
    r"\bpercent\w*",  # percent, percentage(s), percentile — nothing innocent starts with "percent"
    r"\bon a scale\b",  # "on a scale of 1 to 10" — the rating idiom (specific, not bare "scale")
    f"[{_PERCENT_SIGNS}]",
    # The direct number-asks the score/rate/rank vocabulary never covered: a prompt can violate
    # INV-2 without ever saying "score" ("Return a number between 0 and 100", "Report your
    # confidence as a decimal"). All are zero-ambiguity INSIDE a prompt asset, which holds only
    # instructions to the model and never product prose (ADR-0025 precision-first).
    r"\ba number\b",
    r"\bas an? (?:integer|number|decimal|float)\b",
    r"\bhow many\b",
    r"\bprobabilit(?:y|ies)\b",
    r"\bconfidence\b",
    r"\bout of (?:\d+|five|ten|twenty|a hundred)\b",  # was only 100/ten/10 — "out of 5" slipped
    # Arabic — substrings (a prefixed form like النسبة/بنسبة is covered). See the docstring's KNOWN
    # GAPS for the homograph-blocked forms deliberately left uncaught.
    r"نسبة",  # percentage/ratio
    r"قيّم",  # evaluate (imperative, with shadda)
    r"تقييم",  # evaluation (also التقييم، تقييمات)
    r"رتّب",  # rank/order (imperative, with shadda)
    r"رتب",  # rank/order (bare; also رتبة)
    r"درج(?:ة|ات)",  # grade/score — singular AND plural (درجة، درجات); not bare درج (drawer)
]
PATTERN = re.compile("|".join(PATTERNS), re.IGNORECASE)


def line_offense(line: str) -> str | None:
    """The needle this line hits, on the RAW text or on any normalised spelling of it (None = ok).

    Additive by design: a needle that genuinely wants a raw character still matches the raw pass,
    and every obfuscated spelling the product already folds together is matched as well.
    """
    if (hit := PATTERN.search(line)) is not None:
        return hit.group(0)
    for variant in matching_variants(line):
        if variant is None:  # the domain refused to normalise it — unverifiable, so fail closed
            return "unnormalisable line (INV-9) — cannot verify, refusing"
        if (hit := PATTERN.search(variant)) is not None:
            return hit.group(0)
    return None


def scan_text(text: str, path: Path) -> list[str]:
    return [
        f"{path}:{lineno}: matched {offense!r} in: {line.strip()}"
        for lineno, line in enumerate(text.splitlines(), start=1)
        if (offense := line_offense(line)) is not None
    ]


def main() -> int:
    print(f"scanning prompts dir: {PROMPTS_DIR}")
    if not PROMPTS_DIR.exists():
        print(f"prompts dir not found: {PROMPTS_DIR} — did it move?")
        return 1

    offenders: list[str] = []
    scanned = 0
    for path in sorted(PROMPTS_DIR.rglob("*")):
        if not path.is_file():
            continue
        raw = path.read_bytes()
        scanned += 1
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            offenders.append(f"{path}: undecodable (not valid UTF-8) — cannot verify (fail closed)")
            continue
        offenders.extend(scan_text(text, path))

    for offender in offenders:
        print(offender)
    if offenders:
        print(f"\nINV-2: {len(offenders)} prompt issue(s) — a prompt must never ask for a number.")
        return 1
    # A PARTIAL scope is as bad as an empty one and used to be invisible here: copying 1 of the 4
    # assets into a tmp dir and pointing the guard at it returned 0, with no output at all on the
    # success path. The floor and the printed count fix both halves (INV-4).
    return report(scanned, SCOPE_FLOOR, "prompt assets")


if __name__ == "__main__":
    sys.exit(main())
