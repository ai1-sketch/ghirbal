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
