// Shared DOM handles + tiny element helpers. Element refs resolve at module load, which (for a
// type="module" script — deferred by default) runs after the HTML is parsed. Grouped by wizard screen.

const $ = (id) => document.getElementById(id);

export const stepperEl = $("stepper");

// Screen 1 — upload
export const screenUploadEl = $("screen-upload");
export const cvsEl = $("cvs");
export const uploadCountEl = $("upload-count");
export const uploadNextEl = $("upload-next");

// Screen 2 — job description
export const screenJdEl = $("screen-jd");
export const jdEl = $("jd");
export const jdNoteEl = $("jd-note");
export const jdBackEl = $("jd-back");
export const jdSkipEl = $("jd-skip");
export const jdNextEl = $("jd-next");

// Screen 3 — criteria (edit + review views share this section)
export const screenCriteriaEl = $("screen-criteria");
export const criteriaEditEl = $("criteria-edit");
export const criteriaReviewEl = $("criteria-review");
export const mustsEl = $("musts");
export const nicesEl = $("nices");
export const criteriaNoteEl = $("criteria-note");
export const criteriaSuggestedNoteEl = $("criteria-suggested-note");
export const criteriaBackEl = $("criteria-back");
export const criteriaNextEl = $("criteria-next");

// Screen 4 — run (quick test + start)
export const screenRunEl = $("screen-run");
export const runIntroEl = $("run-intro");
export const runTestResultEl = $("run-test-result");
export const runTestEl = $("run-test");
export const runStartEl = $("run-start");
export const runBackEl = $("run-back");

// Terminal — the roster
export const resultEl = $("result");

// A persistent polite live region (F038): screen changes and batch completion write a short line here
// so assistive tech is announced without spamming every 300ms progress tick. Persistent-in-the-DOM
// (not dynamically inserted) so announcements are reliable across screen readers.
export const liveStatusEl = $("live-status");

// A page-level alert for a stale session (F069): unhidden + filled when a 403 proves the CSRF token
// no longer matches a restarted server. role="alert" announces it the moment it appears.
export const sessionBannerEl = $("session-banner");

// Announce a short message to assistive tech via the polite live region. Guarded so a missing element
// (e.g. an isolated render) is a no-op, never a throw.
export function announce(text) {
  if (liveStatusEl) liveStatusEl.textContent = text;
}

// Which top-level <section> hosts each reducer screen (criteriaEdit/criteriaReview share one section;
// the controller toggles the edit vs review sub-view within it).
export const SECTION_FOR = {
  upload: screenUploadEl,
  jd: screenJdEl,
  criteriaEdit: screenCriteriaEl,
  criteriaReview: screenCriteriaEl,
  run: screenRunEl,
  results: resultEl,
};

export function chip(cls, text) {
  const span = document.createElement("span");
  span.className = "chip " + cls;
  span.textContent = text;
  return span;
}

// One builder for a wizard <button> (the 3rd repetition — was hand-rolled in wizard_view, batch, and
// the export bar). `id` is optional: a delegated handler keys on it, an inline listener doesn't.
export function button(text, cls, id) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = cls;
  if (id) b.id = id;
  b.textContent = text;
  return b;
}
