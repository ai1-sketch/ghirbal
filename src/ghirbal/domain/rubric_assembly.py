"""Assemble one approval-pending Rubric from requirement drafts of >=1 sources (ADR-0015).

A pure fold beside compute_coverage: order (must-have first), assign ids, hash a version, never
approve (INV-8). Deliberately NO dedup — the human approval gate is the dedup surface, and a lossy
key would over-merge distinct requirements (عُمان vs عمّان) or demote a must-have. Add it only when
a real duplicate shows up in use (R-CODE-9).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from ghirbal.domain.errors import EmptyRubric, ResourceLimitExceeded
from ghirbal.domain.limits import MAX_REQUIREMENTS
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.untrusted_text import has_injection_markers
from ghirbal.domain.value_objects import (
    RequirementCategory,
    RequirementId,
    RubricSource,
    RubricVersion,
)


@dataclass(frozen=True)
class RequirementDraft:
    """A proposed requirement — no id, no approval; unrepresentable as scorable (R-CODE-2)."""

    text: str
    category: RequirementCategory
    source: RubricSource


def _order_key(draft: RequirementDraft) -> int:
    return 0 if draft.category is RequirementCategory.MUST_HAVE else 1


def jd_injection_suspected(jd_context: str) -> bool:
    """Whether the JD structurally tried to instruct the model — the ONE definition of that flag.

    STRUCTURAL check only (``has_injection_markers``), never the natural-language detector: the JD
    is recruiter-authored and its flag rides with the rubric to EVERY CV in the batch, so NL false
    positives here would flood the whole roster with review flags (red-team). CEILING (honest): a
    fluent-text injection pasted DIRECTLY into the JD box is therefore NOT flagged here — the JD is
    operator-authored (a weaker threat than candidate CVs), and INV-2 (no number reaches the model),
    INV-3 (re-fetched evidence), and ADR-0027 grounding remain the real defenses. The
    /rubric/suggest wrong-box classifier catches a CV-vs-JD mixup, not injection, and only on an
    optional assist click — it does NOT cover the direct-paste path.

    Single-sourced because assembly (shown at the approval gate) and the storage read path
    (``rubric_from_stored``) must derive it identically, or a stored rubric would carry a DIFFERENT
    flag than the human approved — a roster-wide security decision (INV-9).
    """
    return has_injection_markers(jd_context) if jd_context else False


def rubric_version(requirements: tuple[Requirement, ...], jd_context: str = "") -> RubricVersion:
    """The version of a rubric IS the hash of its content — the one definition of that (INV-6).

    Public because the read path recomputes it: a stored rubric whose content no longer hashes to
    its stored version is corrupt, whether because a field was hashed but never persisted or because
    the row was edited after a human approved it (INV-8).

    Hashes every field incl. source, so two rubrics compare equal only when identical in what a
    human approved. The \\x1f/\\x1e separators cannot occur in sanitized text. An ABSENT JD
    contributes nothing, so a rubric with no JD hashes exactly as it did before ADR-0022 — the
    field is additive, not a silent invalidation of every rubric already approved.
    """
    # weight is canonicalized to float so an int weight (e.g. JSON ``"weight": 1``) hashes
    # identically to the float the read path always produces (rubric_serde float()s it). Without it
    # f"{1}" != f"{1.0}" would re-hash a genuine row as CorruptRubric once INV-8's editable weights
    # arrive. Requirement.__post_init__ already guards finiteness/sign; this guards the repr.
    canonical = "\n".join(
        f"{r.id}\x1f{r.text}\x1f{r.category.value}\x1f{float(r.weight)}\x1f{r.source.value}"
        for r in requirements
    )
    if jd_context:
        canonical += "\x1e" + jd_context
    return RubricVersion(hashlib.sha256(canonical.encode("utf-8")).hexdigest())


def assemble_rubric(drafts: tuple[RequirementDraft, ...], jd_context: str = "") -> Rubric:
    """Fold drafts into one unapproved Rubric: must-have first, ids R1..Rn, hashed version."""
    if not drafts:
        raise EmptyRubric("no requirements from any source")
    if len(drafts) > MAX_REQUIREMENTS:
        raise ResourceLimitExceeded(
            f"{len(drafts)} requirements exceeds the {MAX_REQUIREMENTS}-requirement budget"
        )
    ordered = sorted(drafts, key=_order_key)  # stable: input order preserved within each category
    requirements = tuple(
        Requirement(RequirementId(f"R{i}"), d.text, d.category, source=d.source)
        for i, d in enumerate(ordered, start=1)
    )
    return Rubric(
        requirements,
        version=rubric_version(requirements, jd_context),
        approved=False,
        jd_context=jd_context,
        injection_suspected=jd_injection_suspected(jd_context),  # SSOT with the read path (INV-9)
    )
