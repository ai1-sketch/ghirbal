// The wizard controller (ADR-0024): holds the reducer context, dispatches events, performs the named
// effects (the only place that fetches), and wires the DOM. Flow rules live in wizard.js; rendering in
// wizard_view.js. Loaded as <script type="module">, so no globals leak.

import { assertContract } from "./contract.js";
import { maxBatchCvs, testGate } from "./config.js";
import { postJson } from "./api.js";
import { reduce, initialContext, criteriaAreSuggested } from "./wizard.js";
import { approveRubric, analyzeAll, analyzeOne } from "./batch.js";
import { setRubric } from "./state.js";
import { overBatchCap, batchCapMessage } from "./upload.js";
import { VERDICT_AR } from "./vocab.js";
import * as dom from "./dom.js";
import * as view from "./wizard_view.js";

assertContract(); // fail loud at startup if the UI vocab drifted from the server enums (ADR-0018)

let ctx = initialContext();
let forceAssemble = false; // set after a wrong-box warning so the NEXT assemble uses the human override
const GATE = testGate();

function render() {
  view.showScreen(ctx);
  if (ctx.screen === "upload") view.renderUpload(ctx);
  else if (ctx.screen === "jd") view.renderJd(ctx);
  else if (ctx.screen === "criteriaEdit") view.renderCriteriaEdit(ctx);
  else if (ctx.screen === "criteriaReview") view.renderCriteriaReview(ctx);
  else if (ctx.screen === "run") view.renderRun(ctx, GATE);
}

async function dispatch(event) {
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

async function doSuggest() {
  dom.jdNextEl.disabled = true;
  note(dom.jdNoteEl, "…يقرأ الوصف ويقترح المعايير", "hint");
  try {
    const resp = await postJson("/rubric/suggest", { jd_text: ctx.jdText.trim() });
    const d = resp.ok ? await resp.json() : { not_a_job_description: false };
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
  } finally {
    dom.jdNextEl.disabled = false;
  }
}

async function doAssemble() {
  dom.criteriaNextEl.disabled = true;
  note(dom.criteriaNoteEl, "…جاري تحضير المعايير", "hint");
  try {
    const resp = await postJson("/rubric", {
      must_have_text: ctx.must,
      nice_to_have_text: ctx.nice,
      jd_context: ctx.jdText,
      criteria_suggested: !forceAssemble && criteriaAreSuggested(ctx),
      force_criteria: forceAssemble,
    });
    if (resp.status === 422) return note(dom.criteriaNoteEl, "أضِف متطلبًا واحدًا على الأقل.", "review");
    if (!resp.ok) return note(dom.criteriaNoteEl, "تعذّر تحضير المعايير.", "review");
    const d = await resp.json();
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
  } finally {
    dom.criteriaNextEl.disabled = false;
  }
}

async function doApprove() {
  if (await approveRubric(ctx.rubricVersion)) await dispatch({ type: "approveOk" });
  else note(dom.criteriaNoteEl, "تعذّر الاعتماد.", "review");
}

async function doTest() {
  const files = dom.cvsEl.files || [];
  if (!files.length) return;
  const file = files[0]; // deterministic (first CV) — reproducible, unlike a random pick (Codex)
  dom.runTestEl.disabled = true;
  dom.runTestResultEl.innerHTML = "<p class='muted'>…يحلّل سيرة واحدة</p>";
  try {
    const card = await analyzeOne(file, ctx.rubricVersion);
    if (!card) {
      dom.runTestResultEl.innerHTML = "<p class='review'>تعذّر الاختبار.</p>";
      return;
    }
    renderTestCard(card, file.name);
    await dispatch({ type: "testOk", scorecardId: card.scorecard_id });
  } finally {
    dom.runTestEl.disabled = false;
  }
}

function doRun() {
  return analyzeAll(ctx.rubricVersion); // renders the roster into #result (screen already = results)
}

function renderTestCard(card, filename) {
  const el = dom.runTestResultEl;
  el.innerHTML = "";
  const pct = card.coverage.percent == null ? "—" : Math.round(card.coverage.percent) + "%";
  const flags =
    (card.coverage.must_have_gap ? " · نقص إلزامي" : "") + (card.needs_review ? " · بحاجة مراجعة" : "");
  const h = document.createElement("p");
  h.className = "lbl";
  h.textContent = `معاينة: ${filename} — التغطية ${pct}${flags}`;
  el.appendChild(h);
  const ul = document.createElement("ul");
  ul.className = "criteria";
  for (const s of card.scored) {
    const li = document.createElement("li");
    const v = document.createElement("span");
    v.className = "chip v-" + s.verdict;
    v.textContent = VERDICT_AR[s.verdict] || s.verdict;
    li.appendChild(v);
    for (const q of s.evidence) {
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
  tip.textContent = "معاينة لسيرة واحدة — إن بدت خاطئة فارجع وعدّل المعايير، ثم ابدأ تحليل الكل.";
  el.appendChild(tip);
}

function onCriteriaInput() {
  forceAssemble = false; // any edit clears a pending wrong-box override
  dispatch({ type: "criteriaChanged", must: dom.mustsEl.value, nice: dom.nicesEl.value });
}

// ---- wiring ---------------------------------------------------------------------------------------

dom.cvsEl.addEventListener("change", () => {
  const n = dom.cvsEl.files ? dom.cvsEl.files.length : 0;
  if (overBatchCap(n, maxBatchCvs())) {
    dom.uploadCountEl.textContent = batchCapMessage(n, maxBatchCvs());
    dispatch({ type: "filesChanged", nCvs: 0 }); // over-cap can't advance
  } else {
    dispatch({ type: "filesChanged", nCvs: n });
  }
});
dom.uploadNextEl.addEventListener("click", () => dispatch({ type: "toJd" }));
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

render(); // paint the first screen
