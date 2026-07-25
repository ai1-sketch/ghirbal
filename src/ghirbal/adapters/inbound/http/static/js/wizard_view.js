// Rendering for the wizard screens (ADR-0024): the stepper, screen visibility, and each screen's
// dynamic bits. Pure DOM output driven by the reducer's context — no flow rules live here (those are
// in wizard.js), and no fetches (those are in the controller).

import * as dom from "./dom.js";
import { hasAtLeastOneCriterion, criteriaAreSuggested, showTest, canStart } from "./wizard.js";
import { previewRows } from "./preview.js";
import {
  APPROVE_CRITERIA_LABEL,
  CATEGORY_GROUPS,
  CONFIRM_TRUST,
  CRITERIA_REVIEW_HEAD,
  CRITERIA_SUGGESTED_HINT,
  EDIT_CRITERIA_LABEL,
  JD_CONTINUE_ANYWAY_LABEL,
  JD_NEXT_LABEL,
  JD_NOT_JD_WARNING,
  MUST_BADGE,
  MUST_GAP_LABEL,
  NEEDS_REVIEW_LABEL,
  NO_FILES_YET,
  PREVIEW_COVERAGE,
  PREVIEW_PREFIX,
  PREVIEW_TIP,
  SOURCE_AR,
  STEP_LABELS,
  VERDICT_AR,
  batchCapMessage,
  criteriaReviewMeta,
  cvsSelected,
  percentText,
  runIntroGated,
  runIntroReady,
} from "./vocab.js";

// The step `key`s pair with reducer screen keys (non-user-visible); the labels are UI copy (vocab).
const STEPS = [{ key: "upload" }, { key: "jd" }, { key: "criteria" }, { key: "run" }];
// Which step-dot is "current" for each reducer screen; results marks all done.
const DOT_FOR = { upload: 0, jd: 1, criteriaEdit: 2, criteriaReview: 2, run: 3, results: 4 };

export function renderStepper(ctx) {
  const at = DOT_FOR[ctx.screen] ?? 0;
  dom.stepperEl.innerHTML = "";
  STEPS.forEach((step, i) => {
    const dot = document.createElement("span");
    dot.className = "step" + (i === at ? " current" : i < at ? " done" : "");
    if (i === at) dot.setAttribute("aria-current", "step");
    dot.textContent = STEP_LABELS[step.key];
    dom.stepperEl.appendChild(dot);
  });
}

// Flip section visibility: exactly one screen is shown; within criteria, toggle edit vs review.
export function showScreen(ctx) {
  for (const el of new Set(Object.values(dom.SECTION_FOR))) el.hidden = true;
  const section = dom.SECTION_FOR[ctx.screen];
  if (section) section.hidden = false;
  dom.criteriaEditEl.hidden = ctx.screen !== "criteriaEdit";
  dom.criteriaReviewEl.hidden = ctx.screen !== "criteriaReview";
  renderStepper(ctx);
  _focusScreenHeading(ctx);
}

// The heading to focus for each wizard screen (F038). criteriaEdit/criteriaReview share one heading;
// `results` has no static heading — the roster/running renders (results.js) move focus themselves once
// their content exists, so it is deliberately absent here.
const _HEADING_FOR = {
  upload: "screen-upload-h",
  jd: "screen-jd-h",
  criteriaEdit: "screen-criteria-h",
  criteriaReview: "screen-criteria-h",
  run: "screen-run-h",
};

let _focusedScreen; // the screen focus last MOVED to — so same-screen re-renders (a keystroke) never
//                     steal focus from a textarea mid-type, and the first paint doesn't grab focus.

// Move focus to the incoming screen's heading on a REAL transition, so a keyboard/SR user lands on the
// new screen instead of dropping to <body> when the old section is hidden (F038). Skipped on a
// same-screen re-render (typing) and on the very first paint (no jarring auto-focus on load).
function _focusScreenHeading(ctx) {
  if (ctx.screen === _focusedScreen) return;
  const firstPaint = _focusedScreen === undefined;
  _focusedScreen = ctx.screen;
  if (firstPaint) return;
  const el = _HEADING_FOR[ctx.screen] && document.getElementById(_HEADING_FOR[ctx.screen]);
  if (el) {
    el.tabIndex = -1; // headings are not focusable by default; make it programmatically focusable
    el.focus();
  }
}

// Single writer for the upload count/message (Fable F2): over the batch cap, show WHY advance is
// blocked (the cap message) instead of a misleading "no files selected".
export function renderUpload(ctx, max) {
  if (ctx.nCvs > max) {
    dom.uploadCountEl.textContent = batchCapMessage(ctx.nCvs, max);
    dom.uploadNextEl.disabled = true;
    return;
  }
  dom.uploadCountEl.textContent = ctx.nCvs ? cvsSelected(ctx.nCvs) : NO_FILES_YET;
  dom.uploadNextEl.disabled = ctx.nCvs < 1;
}

// The JD screen shows a non-blocking "this may not be a JD" warning; the primary then means
// "continue anyway" (INV-8 — the human decides). Absent the warning it means "suggest + go".
export function renderJd(ctx) {
  // Sync the JD box from context so render() fully reflects ctx (like renderCriteriaEdit). Guarded to
  // not disturb the caret mid-type (value already equals ctx); the load-bearing case is a reset —
  // "ابدأ من جديد" sets jdText="" and this clears the stale textarea instead of leaving old prose.
  if (dom.jdEl.value !== ctx.jdText) dom.jdEl.value = ctx.jdText;
  if (ctx.jdIsNotJd) {
    _note(dom.jdNoteEl, JD_NOT_JD_WARNING, "review");
    dom.jdNextEl.textContent = JD_CONTINUE_ANYWAY_LABEL;
  } else {
    dom.jdNoteEl.hidden = true;
    dom.jdNextEl.textContent = JD_NEXT_LABEL;
  }
}

export function renderCriteriaEdit(ctx) {
  // Sync the boxes from context (e.g. a suggestion prefill). Setting .value programmatically fires no
  // "input" event, so it does not count as a human edit (that is the whole snapshot-origin trick); the
  // guard avoids disturbing the caret while the human is typing (value already equals ctx).
  if (dom.mustsEl.value !== ctx.must) dom.mustsEl.value = ctx.must;
  if (dom.nicesEl.value !== ctx.nice) dom.nicesEl.value = ctx.nice;
  if (criteriaAreSuggested(ctx) && (ctx.must || ctx.nice)) {
    _note(dom.criteriaSuggestedNoteEl, CRITERIA_SUGGESTED_HINT, "hint");
  } else {
    dom.criteriaSuggestedNoteEl.hidden = true;
  }
  dom.criteriaNextEl.disabled = !hasAtLeastOneCriterion(ctx);
}

// The deliberate review the human approves (INV-8): criteria grouped by category, then the approve
// gate is the section's primary button (wired by the controller). Renders into #criteria-review.
export function renderCriteriaReview(ctx) {
  const box = dom.criteriaReviewEl;
  box.innerHTML = "";
  const head = document.createElement("p");
  head.className = "lbl";
  head.textContent = CRITERIA_REVIEW_HEAD;
  box.appendChild(head);
  const meta = document.createElement("p");
  meta.className = "confirm-meta muted";
  meta.textContent = criteriaReviewMeta(ctx.requirements.length, ctx.nCvs, ctx.rubricVersion);
  box.appendChild(meta);
  for (const group of CATEGORY_GROUPS) {
    const reqs = ctx.requirements.filter((r) => r.category === group.key);
    if (reqs.length) box.appendChild(_group(group, reqs));
  }
  const trust = document.createElement("p");
  trust.className = "confirm-trust";
  trust.textContent = CONFIRM_TRUST;
  box.appendChild(trust);
  box.appendChild(_reviewActions());
  // A VISIBLE slot on the review screen for an approve failure — the controller writes here, not to
  // the hidden edit-view note (red-team). Looked up by id since this subtree is rebuilt each render.
  const failNote = document.createElement("p");
  failNote.id = "criteria-review-note";
  failNote.hidden = true;
  failNote.setAttribute("aria-live", "polite");
  box.appendChild(failNote);
}

export function renderRun(ctx, gate) {
  // Reconcile the quick-test card from ctx: a preview only belongs to a CURRENT test. After a restart
  // (tested=false) or a criteria edit that invalidated the rubric, clear the stale card so a previous
  // CV's coverage %, verdicts, and verbatim quotes don't linger for a candidate not in this run.
  if (!ctx.tested) dom.runTestResultEl.innerHTML = "";
  const gated = showTest(ctx, gate);
  dom.runIntroEl.textContent = gated ? runIntroGated(ctx.nCvs) : runIntroReady(ctx.nCvs);
  dom.runTestEl.hidden = !gated || ctx.tested;
  dom.runStartEl.hidden = !canStart(ctx, gate);
  dom.runStartEl.disabled = false; // enabled whenever shown; re-derives doRun's in-flight disable here
}

// The deterministic quick-test preview: one CV's real scorecard, into #run-test-result. Numbers are
// rendered from the server-computed coverage (INV-2 — the UI never computes a score); every quote is
// textContent (XSS-safe, INV-7). Lives here, not the controller (rendering belongs to the view).
export function renderTestCard(card, filename) {
  const el = dom.runTestResultEl;
  el.innerHTML = "";
  // Verbatim server value, single-sourced with the roster + export (was Math.round'd here alone).
  const pct = percentText(card.coverage.percent, "—");
  const flags =
    (card.coverage.must_have_gap ? " · " + MUST_GAP_LABEL : "") +
    (card.needs_review ? " · " + NEEDS_REVIEW_LABEL : "");
  const h = document.createElement("p");
  h.className = "lbl";
  // Build with bidi-ISOLATED nodes, not one RTL template string: a filename (LTR/mixed) and the "45%"
  // both sat unisolated inside Arabic copy, so an RTL filename visually transposed the coverage %.
  const fn = document.createElement("bdi");
  fn.textContent = filename;
  const pctBdi = document.createElement("bdi");
  pctBdi.textContent = pct;
  h.append(PREVIEW_PREFIX, fn, PREVIEW_COVERAGE, pctBdi, flags);
  el.appendChild(h);
  const ul = document.createElement("ul");
  ul.className = "criteria";
  // Each verdict is paired with the requirement it judged (F071/F072) — a bare chip list is unusable
  // for the card's own advice ("go fix the offending criterion"). Label via previewRows, like evidence.
  for (const row of previewRows(card)) {
    const li = document.createElement("li");
    const label = document.createElement("bdi");
    label.className = "req-label";
    label.textContent = row.label; // requirement text, falling back to its id (preview.js)
    li.appendChild(label);
    li.appendChild(dom.chip("v-" + row.verdict, VERDICT_AR[row.verdict] || row.verdict)); // shared chip()
    for (const q of row.quotes) {
      const bdi = document.createElement("bdi");
      bdi.className = "quote";
      bdi.textContent = q; // textContent — XSS-safe
      li.appendChild(bdi);
    }
    ul.appendChild(li);
  }
  el.appendChild(ul);
  const tip = document.createElement("p");
  tip.className = "muted";
  tip.textContent = PREVIEW_TIP;
  el.appendChild(tip);
}

// ---- internal helpers -----------------------------------------------------------------------------

function _note(el, text, cls) {
  el.hidden = false;
  el.className = cls;
  el.textContent = text;
}

function _reviewActions() {
  const actions = document.createElement("div");
  actions.className = "wizard-nav";
  const back = dom.button(EDIT_CRITERIA_LABEL, "secondary", "criteria-review-back");
  const approve = dom.button(APPROVE_CRITERIA_LABEL, "primary", "criteria-approve");
  const mid = document.createElement("span");
  mid.className = "nav-mid";
  mid.appendChild(approve);
  actions.appendChild(back);
  actions.appendChild(mid);
  return actions;
}

function _group(group, reqs) {
  const box = document.createElement("section");
  box.className = "cat-group";
  const h = document.createElement("p");
  h.className = "cat-head";
  const title = document.createElement("span");
  title.textContent = group.title;
  const count = document.createElement("span");
  count.className = "band-count";
  count.textContent = "(" + reqs.length + ")";
  h.appendChild(title);
  h.appendChild(count);
  box.appendChild(h);
  const list = document.createElement("ul");
  list.className = "criteria";
  for (const r of reqs) {
    const li = document.createElement("li");
    if (group.must) {
      const badge = document.createElement("span");
      badge.className = "must-badge";
      badge.textContent = MUST_BADGE;
      li.appendChild(badge);
    }
    const bdi = document.createElement("bdi");
    bdi.textContent = r.text; // textContent, never innerHTML — XSS-safe
    li.appendChild(bdi);
    // Provenance: a criterion the model drafted from the JD (kept verbatim) is badged so the human
    // scrutinises machine-authored text (ADR-0015). SOURCE_AR maps "typed" to "" => no badge.
    const provenance = SOURCE_AR[r.source] || "";
    if (provenance) {
      const jd = document.createElement("span");
      jd.className = "jd-badge";
      jd.textContent = provenance;
      li.appendChild(jd);
    }
    list.appendChild(li);
  }
  box.appendChild(list);
  return box;
}
