// Pair each quick-test verdict with the requirement it judged (F071/F072). The quick test exists so a
// recruiter can sanity-check the rubric on one real CV before a long batch (ADR-0024) — a bare list of
// verdict chips + quotes is unusable if you cannot tell WHICH criterion each verdict belongs to, so the
// card's own advice ("go back and fix the offending criterion") is unactionable. This is the pure data
// step: card -> one row per scored requirement, each carrying its human label. wizard_view.renderTestCard
// turns each row into a labelled <bdi> + chip + quotes. Kept DOM-free (wizard_view imports dom.js, which
// resolves element refs at load) so the pairing is node-tested, exactly like the evidence panel it
// mirrors. The label falls back to the requirement id when the rubric map lacks it (evidence.js:75).
import { rubricById } from "./state.js";

export function previewRows(card, labelFor = (id) => rubricById[id] || id) {
  return card.scored.map((s) => ({
    label: labelFor(s.requirement_id),
    verdict: s.verdict,
    quotes: s.evidence,
  }));
}
