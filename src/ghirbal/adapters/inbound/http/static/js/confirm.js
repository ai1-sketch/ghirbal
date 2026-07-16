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
  // The server classifies the criteria (a model call) — show a working state during the short wait.
  confirmEl.hidden = false;
  confirmEl.innerHTML = "<p class='muted'>...جاري تحضير المعايير</p>";
  const resp = await postJson("/rubric", {
    must_have_text: mustsEl.value,
    nice_to_have_text: nicesEl.value,
    jd_context: jdEl.value,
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
  renderConfirm(await resp.json());
}

// Never auto-advances; "عدّل" returns to the form to change the criteria or files.
function renderConfirm(rubric) {
  confirmEl.innerHTML = "";
  setRubric(rubric.requirements); // labels for the evidence panel (S3)

  // Non-blocking warning (never a rule, never a block — INV-8): the model judged the criteria box to
  // hold a whole DOCUMENT (a CV/JD), not criteria. It decides by TYPE, not length, so it catches a
  // long single criterion (fine) vs a newline-pasted document (wrong) that a length rule can't.
  if (rubric.criteria_look_like_document) {
    const warn = document.createElement("p");
    warn.className = "review";
    warn.textContent =
      "ما في خانة المعايير يبدو مستندًا كاملًا (سيرة ذاتية أو وصف وظيفي)، لا قائمة معايير. راجِعه — ضع الوصف في خانته، والسِيَر في خانة الملفات، واكتب المعايير سطرًا سطرًا. القرار لك.";
    confirmEl.appendChild(warn);
  }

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
