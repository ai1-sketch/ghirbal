// The wizard controller (ADR-0024): holds the reducer context, dispatches events, performs the named
// effects (the only place that fetches), and wires the DOM. Flow rules live in wizard.js; rendering in
// wizard_view.js. Loaded as <script type="module">, so no globals leak.

import { assertContract } from "./contract.js";
import { maxBatchCvs, testGate } from "./config.js";
import { onForbidden, postJson } from "./api.js";
import { reduce, initialContext, criteriaSuggestedSignal, forceCriteria } from "./wizard.js";
import { approveRubric, analyzeAll, analyzeOne } from "./batch.js";
import { acceptDrop } from "./upload.js";
import { makeGenerationGuard } from "./gen.js";
import {
  ASSEMBLE_FAILED,
  ASSEMBLING_HINT,
  APPROVE_FAILED,
  DRAFT_MAYBE_TRUNCATED,
  NEED_ONE_CRITERION,
  SERVER_ERR,
  SESSION_STALE_MSG,
  SUGGESTING_HINT,
  TESTING_ONE_HINT,
  TEST_FAILED,
  WRONG_BOX_WARNING,
} from "./vocab.js";
import { setRubric } from "./state.js";
import * as dom from "./dom.js";
import * as view from "./wizard_view.js";

assertContract(); // fail loud at startup if the UI vocab drifted from the server enums (ADR-0018)

let ctx = initialContext();
// The stale-response race guard (gen.js): every dispatch bumps it; an in-flight effect stamps it at
// launch and drops its result after each await if the world moved on (the user typed, navigated, or
// Skipped). PRIMARY defense against the U1/U2/U3 races; the reducer's screen-guards are the backstop.
// Extracted so the staleness decision is node-tested without the DOM (ADR-0024, F073/F074).
const guard = makeGenerationGuard();
const GATE = testGate();

function render() {
  view.showScreen(ctx);
  if (ctx.screen === "upload") view.renderUpload(ctx, maxBatchCvs());
  else if (ctx.screen === "jd") view.renderJd(ctx);
  else if (ctx.screen === "criteriaEdit") view.renderCriteriaEdit(ctx);
  else if (ctx.screen === "criteriaReview") view.renderCriteriaReview(ctx);
  else if (ctx.screen === "run") view.renderRun(ctx, GATE);
}

async function dispatch(event) {
  guard.bump(); // supersede any in-flight effect; the wrong-box override is now scoped in the reducer
  const out = reduce(ctx, event);
  ctx = out.ctx;
  render();
  if (out.effect) await perform(out.effect);
}

function perform(effect) {
  if (effect === "suggest") return doSuggest();
  if (effect === "assemble") return doAssemble();
  if (effect === "approve") return doApprove();
  if (effect === "analyzeOne") return doTest();
  if (effect === "analyzeAll") return doRun();
}

function note(el, text, cls) {
  el.hidden = false;
  el.className = cls;
  el.textContent = text;
}

// A network/server failure during a wizard step (e.g. the local server was stopped): show recovery
// guidance (vocab.SERVER_ERR) instead of leaving the "…reading/assembling" hint stuck, and swallow the
// rejection so it isn't an unhandled promise (the batch path already does this; the steps did not).
async function doSuggest() {
  const started = guard.stamp();
  dom.jdNextEl.disabled = true;
  note(dom.jdNoteEl, SUGGESTING_HINT, "hint");
  try {
    const resp = await postJson("/rubric/suggest", { jd_text: ctx.jdText.trim() });
    if (!guard.isCurrent(started)) return void (dom.jdNoteEl.hidden = true); // dropped — clear the hint
    // fetch does NOT reject on 4xx/5xx (a stale session credential 403s after a server restart), so
    // an HTTP failure lands HERE, not in the catch below. Show recovery and do NOT advance with an
    // empty suggestion the human would misread as "the JD produced nothing" (red-team).
    if (!resp.ok) {
      // A 403 is a stale-session restart: the global onForbidden banner already gives the honest
      // "reload the page" guidance (F069), so don't also show the misleading "…try again" here.
      if (resp.status === 403) return void (dom.jdNoteEl.hidden = true);
      return note(dom.jdNoteEl, SERVER_ERR, "review");
    }
    const d = await resp.json();
    if (!guard.isCurrent(started)) return void (dom.jdNoteEl.hidden = true); // same-screen JD edit raced here
    await dispatch({
      type: "suggestResult",
      notJd: !!d.not_a_job_description,
      must: d.must_have_text || "",
      nice: d.nice_to_have_text || "",
    });
    // A cut draft is flagged so the human knows to complete it (the suggestion may be partial).
    if (!d.not_a_job_description && d.truncated) {
      note(dom.criteriaSuggestedNoteEl, DRAFT_MAYBE_TRUNCATED, "hint");
    }
  } catch {
    if (guard.isCurrent(started)) note(dom.jdNoteEl, SERVER_ERR, "review");
  } finally {
    dom.jdNextEl.disabled = false;
  }
}

async function doAssemble() {
  const started = guard.stamp();
  dom.criteriaNextEl.disabled = true;
  note(dom.criteriaNoteEl, ASSEMBLING_HINT, "hint");
  try {
    const resp = await postJson("/rubric", {
      must_have_text: ctx.must,
      nice_to_have_text: ctx.nice,
      jd_context: ctx.jdText,
      // The origin signals are PURE functions of ctx now (wizard.js) — the wrong-box override lives in
      // reducer state, never a controller flag. force_criteria forces past a wrong-box warning;
      // criteria_suggested may let the server skip the classify only when NOT overriding (ADR-0015).
      criteria_suggested: criteriaSuggestedSignal(ctx),
      force_criteria: forceCriteria(ctx),
      // The suggestion snapshot, so the server badges each kept-verbatim line "from the JD" at the
      // approval gate (ADR-0015). null before any suggest — or after a shed (wizard.js
      // _shedStaleSuggestion) once the human edited a box — => "" => those lines read as typed. That
      // best-effort limit (safe direction: under-claims AI origin) is documented in ADR-0015.
      suggested_must_have: ctx.suggested?.must ?? "",
      suggested_nice_to_have: ctx.suggested?.nice ?? "",
    });
    if (!guard.isCurrent(started)) return void (dom.criteriaNoteEl.hidden = true); // dropped — clear the hint
    if (resp.status === 422) return note(dom.criteriaNoteEl, NEED_ONE_CRITERION, "review");
    // A 403 is a stale-session restart — the onForbidden banner explains it; don't stack a generic note.
    if (resp.status === 403) return void (dom.criteriaNoteEl.hidden = true);
    if (!resp.ok) return note(dom.criteriaNoteEl, ASSEMBLE_FAILED, "review");
    const d = await resp.json();
    if (!guard.isCurrent(started)) return void (dom.criteriaNoteEl.hidden = true);
    if (d.criteria_look_like_document) {
      // Let the reducer ARM the override (pressing "review" again forces it, INV-8), then show the
      // warning. The flow rule lives in wizard.js; the controller only dispatches + renders the note.
      await dispatch({ type: "assembleResult", isDocument: true });
      return note(dom.criteriaNoteEl, WRONG_BOX_WARNING, "review");
    }
    setRubric(d.requirements); // labels for the evidence panel (S3)
    dom.criteriaNoteEl.hidden = true;
    await dispatch({ type: "assembleResult", isDocument: false, version: d.version, requirements: d.requirements });
  } catch {
    if (guard.isCurrent(started)) note(dom.criteriaNoteEl, SERVER_ERR, "review");
  } finally {
    dom.criteriaNextEl.disabled = false;
  }
}

async function doApprove() {
  const started = guard.stamp();
  const btn = document.getElementById("criteria-approve");
  // Approve happens on the REVIEW screen, so its failure note must live there too. dom.criteriaNoteEl
  // belongs to the (hidden) EDIT view, so a message written there is invisible (red-team). Look the
  // review note up fresh — renderCriteriaReview rebuilds that subtree on every render.
  const noteEl = document.getElementById("criteria-review-note");
  if (btn) btn.disabled = true; // guard the await window against a double-approve (red-team finding 4)
  try {
    const ok = await approveRubric(ctx.rubricVersion);
    if (!guard.isCurrent(started)) return; // the human went back to edit while it ran — drop the approval
    if (ok) await dispatch({ type: "approveOk" });
    else if (noteEl) note(noteEl, APPROVE_FAILED, "review");
  } catch {
    if (guard.isCurrent(started) && noteEl) note(noteEl, SERVER_ERR, "review");
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function doTest() {
  const started = guard.stamp();
  const files = dom.cvsEl.files || [];
  if (!files.length) return;
  const file = files[0]; // deterministic (first CV) — reproducible, unlike a random pick (Codex)
  dom.runTestEl.disabled = true;
  dom.runTestResultEl.innerHTML = "<p class='muted'>" + TESTING_ONE_HINT + "</p>";
  try {
    const card = await analyzeOne(file, ctx.rubricVersion);
    if (!guard.isCurrent(started)) return; // the human navigated away while it ran — drop the preview
    if (!card) {
      dom.runTestResultEl.innerHTML = "<p class='review'>" + TEST_FAILED + "</p>";
      return;
    }
    view.renderTestCard(card, file.name);
    await dispatch({ type: "testOk" });
  } catch {
    // Same styled failure paragraph as the server-said-no path above — a network error is no less
    // a failure, so it gets the same red .review signal (static vocab constant, XSS-safe).
    if (guard.isCurrent(started)) dom.runTestResultEl.innerHTML = "<p class='review'>" + SERVER_ERR + "</p>";
  } finally {
    dom.runTestEl.disabled = false;
  }
}

function doRun() {
  // Capture the generation so an abandoned run (a later restart / fresh start bumps it) drops its late
  // poll instead of painting over the current roster — retry made this path re-entrant.
  const started = guard.stamp();
  dom.runStartEl.disabled = true; // terminal; the roster renders into #result (screen already = results)
  // The run screen's start-over control resets the whole wizard without a page reload (F078), and the
  // batch layer also cancels the live server job before it fires (F013) so nothing is left orphaned.
  return analyzeAll(ctx.rubricVersion, () => guard.isCurrent(started), restartWizard);
}

// Reset to a fresh screening with no page reload: drop the stale file selection so the count matches,
// then dispatch the reducer's `restart`. Shared by the run screen (F078) and the roster delegation.
function restartWizard() {
  dom.cvsEl.value = "";
  dispatch({ type: "restart" });
}

function onCriteriaInput() {
  // The reducer clears any pending wrong-box override on criteriaChanged (_invalidateRubric) — the
  // controller only reports the edit.
  dispatch({ type: "criteriaChanged", must: dom.mustsEl.value, nice: dom.nicesEl.value });
}

// A 403 on ANY call proves the CSRF token baked into this page no longer matches a restarted local
// server (F069): show a persistent, honest, actionable banner. No retry can succeed — only a reload.
onForbidden(() => {
  dom.sessionBannerEl.hidden = false;
  dom.sessionBannerEl.textContent = SESSION_STALE_MSG;
});

function onFilesChanged() {
  dispatch({ type: "filesChanged", nCvs: dom.cvsEl.files ? dom.cvsEl.files.length : 0 });
}

// ---- wiring ---------------------------------------------------------------------------------------

dom.cvsEl.addEventListener("change", onFilesChanged);
// Drag-and-drop onto the zone (F006): the copy advertises it, so implement it. Without preventDefault
// the browser NAVIGATES to a dropped file and destroys all client-held wizard state. The zone copies
// the drop into the real input and runs the SAME filesChanged path as a click-select; a document-level
// guard swallows a stray drop ANYWHERE else so it can't navigate away either.
const dropZone = dom.cvsEl.closest(".drop");
dropZone.addEventListener("dragover", (e) => e.preventDefault());
dropZone.addEventListener("drop", (e) => acceptDrop(e, dom.cvsEl, onFilesChanged));
// Swallow a stray FILE drop anywhere else so it can't navigate the tab away — but ONLY for files, so
// dragging selected text within/between the textareas still works natively (not a file, left alone).
const isFileDrag = (e) => !!e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files");
document.addEventListener("dragover", (e) => isFileDrag(e) && e.preventDefault());
document.addEventListener("drop", (e) => isFileDrag(e) && e.preventDefault());
dom.uploadNextEl.addEventListener("click", () => dispatch({ type: "toJd", max: maxBatchCvs() }));
dom.jdEl.addEventListener("input", () => dispatch({ type: "jdChanged", text: dom.jdEl.value }));
dom.jdBackEl.addEventListener("click", () => dispatch({ type: "back" }));
dom.jdSkipEl.addEventListener("click", () => dispatch({ type: "skipJd" }));
dom.jdNextEl.addEventListener("click", () =>
  dispatch({ type: ctx.jdIsNotJd ? "jdContinueAnyway" : "jdNext" }),
);
dom.mustsEl.addEventListener("input", onCriteriaInput);
dom.nicesEl.addEventListener("input", onCriteriaInput);
dom.criteriaBackEl.addEventListener("click", () => dispatch({ type: "back" }));
dom.criteriaNextEl.addEventListener("click", () => dispatch({ type: "criteriaNext" }));
dom.criteriaReviewEl.addEventListener("click", (e) => {
  if (e.target.id === "criteria-approve") dispatch({ type: "approve" });
  else if (e.target.id === "criteria-review-back") dispatch({ type: "editFromReview" });
});
dom.runBackEl.addEventListener("click", () => dispatch({ type: "back" }));
dom.runTestEl.addEventListener("click", () => dispatch({ type: "test", testGate: GATE }));
dom.runStartEl.addEventListener("click", () => dispatch({ type: "start", testGate: GATE }));
// Recovery from a batch failure (batch.js renderFailure), delegated like the review actions so the
// dynamically-rendered buttons need no per-render wiring. Retry re-runs the batch (rubric still
// approved); start-over resets to upload and clears the stale file selection so the count matches.
dom.resultEl.addEventListener("click", (e) => {
  // No double-submit guard needed here: analyzeAll's first line synchronously replaces #result
  // (removing this button) before its first await, so a second click can't land (see batch.js).
  if (e.target.id === "result-retry") doRun();
  else if (e.target.id === "result-restart") restartWizard();
});

render(); // paint the first screen
