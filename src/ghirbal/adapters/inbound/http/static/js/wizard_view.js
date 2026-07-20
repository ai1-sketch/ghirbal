// Rendering for the wizard screens (ADR-0024): the stepper, screen visibility, and each screen's
// dynamic bits. Pure DOM output driven by the reducer's context — no flow rules live here (those are
// in wizard.js), and no fetches (those are in the controller).

import * as dom from "./dom.js";
import { hasAtLeastOneCriterion, criteriaAreSuggested, showTest, canStart } from "./wizard.js";
import { batchCapMessage } from "./upload.js";
import { CATEGORY_GROUPS, SOURCE_AR, VERDICT_AR } from "./vocab.js";

const STEPS = [
  { key: "upload", label: "السِّيَر" },
  { key: "jd", label: "الوصف" },
  { key: "criteria", label: "المعايير" },
  { key: "run", label: "التحليل" },
];
// Which step-dot is "current" for each reducer screen; results marks all done.
const DOT_FOR = { upload: 0, jd: 1, criteriaEdit: 2, criteriaReview: 2, run: 3, results: 4 };

export function renderStepper(ctx) {
  const at = DOT_FOR[ctx.screen] ?? 0;
  dom.stepperEl.innerHTML = "";
  STEPS.forEach((step, i) => {
    const dot = document.createElement("span");
    dot.className = "step" + (i === at ? " current" : i < at ? " done" : "");
    if (i === at) dot.setAttribute("aria-current", "step");
    dot.textContent = step.label;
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
}

// Single writer for the upload count/message (Fable F2): over the batch cap, show WHY advance is
// blocked (the cap message) instead of a misleading "no files selected".
export function renderUpload(ctx, max) {
  if (ctx.nCvs > max) {
    dom.uploadCountEl.textContent = batchCapMessage(ctx.nCvs, max);
    dom.uploadNextEl.disabled = true;
    return;
  }
  dom.uploadCountEl.textContent = ctx.nCvs ? `${ctx.nCvs} سيرة مختارة` : "لم تُختَر ملفات بعد.";
  dom.uploadNextEl.disabled = ctx.nCvs < 1;
}

// The JD screen shows a non-blocking "this may not be a JD" warning; the primary then means
// "continue anyway" (INV-8 — the human decides). Absent the warning it means "suggest + go".
export function renderJd(ctx) {
  if (ctx.jdIsNotJd) {
    _note(dom.jdNoteEl, "اكتشف الذكاء الاصطناعي أنّ النصّ لا يبدو وصفًا وظيفيًّا (قد يكون سيرة). قد تكون النتائج غير دقيقة. أتريد المتابعة؟", "review");
    dom.jdNextEl.textContent = "متابعة رغم ذلك ←";
  } else {
    dom.jdNoteEl.hidden = true;
    dom.jdNextEl.textContent = "التالي: المعايير ←";
  }
}

export function renderCriteriaEdit(ctx) {
  // Sync the boxes from context (e.g. a suggestion prefill). Setting .value programmatically fires no
  // "input" event, so it does not count as a human edit (that is the whole snapshot-origin trick); the
  // guard avoids disturbing the caret while the human is typing (value already equals ctx).
  if (dom.mustsEl.value !== ctx.must) dom.mustsEl.value = ctx.must;
  if (dom.nicesEl.value !== ctx.nice) dom.nicesEl.value = ctx.nice;
  if (criteriaAreSuggested(ctx) && (ctx.must || ctx.nice)) {
    _note(dom.criteriaSuggestedNoteEl, "هذه مسوّدة مقترَحة من الوصف — راجِعها وعدّلها بحرّية؛ القرار لك.", "hint");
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
  head.textContent = "راجِع المعايير قبل الاعتماد — القرار لك:";
  box.appendChild(head);
  const meta = document.createElement("p");
  meta.className = "confirm-meta muted";
  meta.textContent = `${ctx.requirements.length} معايير · ${ctx.nCvs} سيرة · النسخة ${(ctx.rubricVersion || "").slice(0, 8)}`;
  box.appendChild(meta);
  for (const group of CATEGORY_GROUPS) {
    const reqs = ctx.requirements.filter((r) => r.category === group.key);
    if (reqs.length) box.appendChild(_group(group, reqs));
  }
  const trust = document.createElement("p");
  trust.className = "confirm-trust";
  trust.textContent = "لن يُرفض أحد تلقائيًا — القرار النهائي لك.";
  box.appendChild(trust);
  box.appendChild(_reviewActions());
}

export function renderRun(ctx, gate) {
  const gated = showTest(ctx, gate);
  dom.runIntroEl.textContent = gated
    ? `لديك ${ctx.nCvs} سيرة. جرّب سيرةً واحدة أوّلًا لترى نتيجةً حقيقيّة قبل تحليل الكل.`
    : `جاهز لتحليل ${ctx.nCvs} سيرة.`;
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

// ---- internal helpers -----------------------------------------------------------------------------

function _note(el, text, cls) {
  el.hidden = false;
  el.className = cls;
  el.textContent = text;
}

function _reviewActions() {
  const actions = document.createElement("div");
  actions.className = "wizard-nav";
  const back = _btn("→ عدّل المعايير", "secondary", "criteria-review-back");
  const approve = _btn("اعتمد المعايير ←", "primary", "criteria-approve");
  const mid = document.createElement("span");
  mid.className = "nav-mid";
  mid.appendChild(approve);
  actions.appendChild(back);
  actions.appendChild(mid);
  return actions;
}

function _btn(text, cls, id) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = cls;
  b.id = id;
  b.textContent = text;
  return b;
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
      badge.textContent = "إلزامي";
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
