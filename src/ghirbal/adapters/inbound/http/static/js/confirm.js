// Step 1 + the one human gate (INV-8): assemble criteria on the server (stored PENDING), show them
// grouped by category for a deliberate review, and only advance on an explicit approval click.

import { postJson } from "./api.js";
import { maxBatchCvs } from "./config.js";
import { confirmEl, cvsEl, jdEl, mustsEl, nicesEl, resultEl } from "./dom.js";
import { setRubric } from "./state.js";
import { approveAndAnalyze } from "./batch.js";
import { batchCapMessage, overBatchCap } from "./upload.js";
import { CATEGORY_GROUPS } from "./vocab.js";

export async function prepare() {
  confirmEl.hidden = true;
  resultEl.hidden = true;
  // The hard cap: refuse an over-cap selection at the gate, before any server call or file read, so
  // the platform never accepts more than MAX_BATCH_CVS files (founder-required).
  const nCvs = cvsEl.files ? cvsEl.files.length : 0;
  const max = maxBatchCvs();
  if (overBatchCap(nCvs, max)) {
    confirmEl.hidden = false;
    confirmEl.innerHTML = "<p class='review'>" + batchCapMessage(nCvs, max) + "</p>";
    return;
  }
  await requestRubric(false);
}

// Assemble a rubric from the boxes (the server classifies the text first, a short model call). force=
// true is the human's override after a wrong-box warning: it tells the server to skip the document-
// check and assemble even if the text reads like a document — a real, prose-like criteria list is
// never permanently blocked (INV-8).
async function requestRubric(force) {
  confirmEl.hidden = false;
  confirmEl.innerHTML = "<p class='muted'>...جاري تحضير المعايير</p>";
  const resp = await postJson("/rubric", {
    must_have_text: mustsEl.value,
    nice_to_have_text: nicesEl.value,
    jd_context: jdEl.value,
    force_criteria: force,
  });
  if (resp.status === 422) {
    confirmEl.innerHTML =
      "<p class='review'>أضِف متطلبًا واحدًا على الأقل (إلزاميًا أو مفضّلًا).</p>";
    return;
  }
  if (!resp.ok) {
    confirmEl.innerHTML = "<p class='review'>تعذّر تحضير المعايير.</p>";
    return;
  }
  const rubric = await resp.json();
  // The server refused to assemble because the boxes look like a whole document — there is NO rubric
  // to review. Show the wrong-box warning + the override, never dozens of garbage "criteria" (0022).
  if (rubric.criteria_look_like_document) renderDocumentWarning();
  else renderConfirm(rubric);
}

// The model judged the criteria box to hold a whole document, so the server assembled NOTHING (no
// garbage criteria to rubber-stamp). Offer the two honest choices: fix the boxes (expected), or
// override if the model misread a real, prose-like criteria list (INV-8 — never a hard block).
function renderDocumentWarning() {
  confirmEl.innerHTML = "";
  const warn = document.createElement("p");
  warn.className = "review";
  warn.textContent =
    "ما لصقتَه في خانة المعايير يبدو مستندًا كاملًا (سيرة ذاتية أو وصف وظيفي)، لا قائمة معايير — رجّح أنّه في الخانة الخطأ. لم تُستخرَج أيّ معايير. ضع الوصف في خانته، والسِّيَر في خانة الملفات، واكتب المعايير سطرًا سطرًا.";
  confirmEl.appendChild(warn);

  const actions = document.createElement("div");
  actions.className = "confirm-actions";
  const edit = document.createElement("button");
  edit.type = "button";
  edit.className = "primary"; // fixing the boxes is the expected path
  edit.textContent = "عدّل الخانات";
  edit.addEventListener("click", () => {
    confirmEl.hidden = true; // back to the form to move the text to its right box
  });
  const anyway = document.createElement("button");
  anyway.type = "button";
  anyway.className = "secondary"; // override (INV-8): re-request forcing assembly if the model misread
  anyway.textContent = "هذه معاييري فعلًا — استخدمها";
  anyway.addEventListener("click", () => requestRubric(true));
  actions.appendChild(edit);
  actions.appendChild(anyway);
  confirmEl.appendChild(actions);
}

// Never auto-advances; "عدّل" returns to the form. The deliberate review the human approves (INV-8):
// scope + provenance, criteria grouped, then the approve gate.
function renderConfirm(rubric) {
  confirmEl.innerHTML = "";
  setRubric(rubric.requirements); // labels for the evidence panel (S3)

  const head = document.createElement("p");
  head.className = "lbl";
  head.textContent = "راجِع المعايير قبل الاعتماد — القرار لك:";
  confirmEl.appendChild(head);

  const meta = document.createElement("p");
  meta.className = "confirm-meta muted";
  const nCvs = cvsEl.files ? cvsEl.files.length : 0;
  // Scope + provenance, so the human approves a SPECIFIC, versioned rubric (INV-8), not a vague list.
  meta.textContent =
    rubric.requirements.length +
    " معايير · " +
    nCvs +
    " سيرة مختارة · النسخة " +
    rubric.version.slice(0, 8);
  confirmEl.appendChild(meta);

  // Mandatory criteria first; render a group only if it has members (typed-only today = all إلزامي).
  // Category keys come from the server enum via CATEGORY_GROUPS (validated at load), not a hardcode.
  for (const g of CATEGORY_GROUPS) {
    const reqs = rubric.requirements.filter((r) => r.category === g.key);
    if (reqs.length) confirmEl.appendChild(renderCriteriaGroup(g, reqs));
  }

  const trust = document.createElement("p");
  trust.className = "confirm-trust";
  trust.textContent = "لن يُرفض أحد تلقائيًا — القرار النهائي لك.";
  confirmEl.appendChild(trust);

  confirmEl.appendChild(confirmActions(rubric.version));
}

function confirmActions(version) {
  const actions = document.createElement("div");
  actions.className = "confirm-actions";
  const edit = document.createElement("button");
  edit.type = "button";
  edit.className = "secondary";
  edit.textContent = "عدّل";
  edit.addEventListener("click", () => {
    confirmEl.hidden = true; // back to the form to change criteria/files, then re-prepare
  });
  const approve = document.createElement("button");
  approve.type = "button";
  approve.className = "primary";
  approve.textContent = "اعتمد المعايير وحلّل السِّيَر";
  approve.addEventListener("click", () => approveAndAnalyze(version));
  actions.appendChild(edit);
  actions.appendChild(approve);
  return actions;
}

function renderCriteriaGroup(group, reqs) {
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
    list.appendChild(li);
  }
  box.appendChild(list);
  return box;
}
