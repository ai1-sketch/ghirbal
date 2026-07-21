// The wizard controller (ADR-0024): holds the reducer context, dispatches events, performs the named
// effects (the only place that fetches), and wires the DOM. Flow rules live in wizard.js; rendering in
// wizard_view.js. Loaded as <script type="module">, so no globals leak.

import { assertContract } from "./contract.js";
import { maxBatchCvs, testGate } from "./config.js";
import { postJson } from "./api.js";
import { reduce, initialContext, criteriaAreSuggested } from "./wizard.js";
import { approveRubric, analyzeAll, analyzeOne } from "./batch.js";
import { setRubric } from "./state.js";
import * as dom from "./dom.js";
import * as view from "./wizard_view.js";

assertContract(); // fail loud at startup if the UI vocab drifted from the server enums (ADR-0018)

let ctx = initialContext();
let forceAssemble = false; // set after a wrong-box warning so the NEXT assemble uses the human override
// A monotonically-rising generation stamp. Every dispatch bumps it; an in-flight effect captures the
// value at launch and, after its await, drops its result if the world moved on since (the user typed,
// navigated, or Skipped). This is the PRIMARY defense against stale-response races (red-team U1/U2/U3);
// the reducer's screen-guards are the backstop.
let gen = 0;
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
  gen += 1;
  const out = reduce(ctx, event);
  ctx = out.ctx;
  if (ctx.screen !== "criteriaEdit") forceAssemble = false; // the override is scoped to the edit screen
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
// guidance instead of leaving the "…reading/assembling" hint stuck, and swallow the rejection so it
// isn't an unhandled promise (the batch path already does this; the wizard steps did not — red-team).
const SERVER_ERR = "تعذّر الاتصال بالخادم المحلّي — حاوِل مجدّدًا.";

async function doSuggest() {
  const started = gen;
  dom.jdNextEl.disabled = true;
  note(dom.jdNoteEl, "…يقرأ الوصف ويقترح المعايير", "hint");
  try {
    const resp = await postJson("/rubric/suggest", { jd_text: ctx.jdText.trim() });
    if (started !== gen) return void (dom.jdNoteEl.hidden = true); // dropped — clear the "…reading" hint
    // fetch does NOT reject on 4xx/5xx (a stale session credential 403s after a server restart), so
    // an HTTP failure lands HERE, not in the catch below. Show recovery and do NOT advance with an
    // empty suggestion the human would misread as "the JD produced nothing" (red-team).
    if (!resp.ok) return note(dom.jdNoteEl, SERVER_ERR, "review");
    const d = await resp.json();
    if (started !== gen) return void (dom.jdNoteEl.hidden = true); // same-screen JD edit raced here too
    await dispatch({
      type: "suggestResult",
      notJd: !!d.not_a_job_description,
      must: d.must_have_text || "",
      nice: d.nice_to_have_text || "",
    });
    // A cut draft is flagged so the human knows to complete it (the suggestion may be partial).
    if (!d.not_a_job_description && d.truncated) {
      note(dom.criteriaSuggestedNoteEl, "مسوّدة مقترَحة — قد تكون ناقصة، أكمِلها وعدّلها؛ القرار لك.", "hint");
    }
  } catch {
    if (started === gen) note(dom.jdNoteEl, SERVER_ERR, "review");
  } finally {
    dom.jdNextEl.disabled = false;
  }
}

async function doAssemble() {
  const started = gen;
  dom.criteriaNextEl.disabled = true;
  note(dom.criteriaNoteEl, "…جاري تحضير المعايير", "hint");
  try {
    const resp = await postJson("/rubric", {
      must_have_text: ctx.must,
      nice_to_have_text: ctx.nice,
      jd_context: ctx.jdText,
      criteria_suggested: !forceAssemble && criteriaAreSuggested(ctx),
      force_criteria: forceAssemble,
      // The suggestion snapshot, so the server badges each kept-verbatim line "from the JD" at the
      // approval gate (ADR-0015). null before any suggest — or after a shed (wizard.js
      // _shedStaleSuggestion) once the human edited a box — => "" => those lines read as typed. That
      // best-effort limit (safe direction: under-claims AI origin) is documented in ADR-0015.
      suggested_must_have: ctx.suggested?.must ?? "",
      suggested_nice_to_have: ctx.suggested?.nice ?? "",
    });
    if (started !== gen) return void (dom.criteriaNoteEl.hidden = true); // dropped — clear the hint
    if (resp.status === 422) return note(dom.criteriaNoteEl, "أضِف متطلبًا واحدًا على الأقل.", "review");
    if (!resp.ok) return note(dom.criteriaNoteEl, "تعذّر تحضير المعايير.", "review");
    const d = await resp.json();
    if (started !== gen) return void (dom.criteriaNoteEl.hidden = true);
    if (d.criteria_look_like_document) {
      forceAssemble = true; // pressing "review" again now overrides the warning (INV-8)
      return note(
        dom.criteriaNoteEl,
        "ما كتبتَه يبدو مستندًا كاملًا (سيرة أو وصف)، لا قائمة معايير. عدّله — أو اضغط «راجِع» مجدّدًا لاستخدامه كما هو.",
        "review",
      );
    }
    forceAssemble = false;
    setRubric(d.requirements); // labels for the evidence panel (S3)
    dom.criteriaNoteEl.hidden = true;
    await dispatch({ type: "assembleResult", isDocument: false, version: d.version, requirements: d.requirements });
  } catch {
    if (started === gen) note(dom.criteriaNoteEl, SERVER_ERR, "review");
  } finally {
    dom.criteriaNextEl.disabled = false;
  }
}

async function doApprove() {
  const started = gen;
  const btn = document.getElementById("criteria-approve");
  // Approve happens on the REVIEW screen, so its failure note must live there too. dom.criteriaNoteEl
  // belongs to the (hidden) EDIT view, so a message written there is invisible (red-team). Look the
  // review note up fresh — renderCriteriaReview rebuilds that subtree on every render.
  const noteEl = document.getElementById("criteria-review-note");
  if (btn) btn.disabled = true; // guard the await window against a double-approve (red-team finding 4)
  try {
    const ok = await approveRubric(ctx.rubricVersion);
    if (started !== gen) return; // the human went back to edit while it ran — drop the approval
    if (ok) await dispatch({ type: "approveOk" });
    else if (noteEl) note(noteEl, "تعذّر الاعتماد.", "review");
  } catch {
    if (started === gen && noteEl) note(noteEl, SERVER_ERR, "review");
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function doTest() {
  const started = gen;
  const files = dom.cvsEl.files || [];
  if (!files.length) return;
  const file = files[0]; // deterministic (first CV) — reproducible, unlike a random pick (Codex)
  dom.runTestEl.disabled = true;
  dom.runTestResultEl.innerHTML = "<p class='muted'>…يحلّل سيرة واحدة</p>";
  try {
    const card = await analyzeOne(file, ctx.rubricVersion);
    if (started !== gen) return; // the human navigated away while it ran — drop the preview
    if (!card) {
      dom.runTestResultEl.innerHTML = "<p class='review'>تعذّر الاختبار.</p>";
      return;
    }
    view.renderTestCard(card, file.name);
    await dispatch({ type: "testOk" });
  } catch {
    if (started === gen) dom.runTestResultEl.textContent = SERVER_ERR;
  } finally {
    dom.runTestEl.disabled = false;
  }
}

function doRun() {
  // Capture the generation so an abandoned run (a later restart / fresh start bumps `gen`) drops its
  // late poll instead of painting over the current roster — retry made this path re-entrant.
  const started = gen;
  dom.runStartEl.disabled = true; // terminal; the roster renders into #result (screen already = results)
  return analyzeAll(ctx.rubricVersion, () => started === gen);
}

function onCriteriaInput() {
  forceAssemble = false; // any edit clears a pending wrong-box override
  dispatch({ type: "criteriaChanged", must: dom.mustsEl.value, nice: dom.nicesEl.value });
}

// ---- wiring ---------------------------------------------------------------------------------------

dom.cvsEl.addEventListener("change", () => {
  dispatch({ type: "filesChanged", nCvs: dom.cvsEl.files ? dom.cvsEl.files.length : 0 });
});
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
  else if (e.target.id === "result-restart") {
    dom.cvsEl.value = "";
    dispatch({ type: "restart" });
  }
});

render(); // paint the first screen
