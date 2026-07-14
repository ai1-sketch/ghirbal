"use strict";

const CSRF_TOKEN = document.querySelector('meta[name="csrf-token"]').content;
const VERDICT_LABELS = {
  supported: "متحقّق",
  partial: "جزئي",
  unsupported: "غير متحقّق",
  contradicted: "متناقض",
  unassessable: "غير قابل للتقييم",
};

const cvEl = document.getElementById("cv");
const mustsEl = document.getElementById("musts");
const confirmEl = document.getElementById("confirm");
const resultEl = document.getElementById("result");

async function postJson(url, body) {
  const opts = { method: "POST", headers: { "X-CSRF-Token": CSRF_TOKEN } };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  return fetch(url, opts);
}

function chip(verdict) {
  const span = document.createElement("span");
  span.className = "chip v-" + verdict;
  span.textContent = VERDICT_LABELS[verdict] || verdict;
  return span;
}

// Step 1: assemble the criteria on the server (stored PENDING) and show them for review.
async function prepare() {
  confirmEl.hidden = true;
  resultEl.hidden = true;
  const resp = await postJson("/rubric", { must_have_text: mustsEl.value });
  confirmEl.hidden = false;
  if (resp.status === 422) {
    confirmEl.innerHTML = "<p class='review'>أضِف متطلبًا إلزاميًا واحدًا على الأقل.</p>";
    return;
  }
  if (!resp.ok) {
    confirmEl.innerHTML = "<p class='review'>تعذّر تحضير المعايير.</p>";
    return;
  }
  renderConfirm(await resp.json());
}

function renderConfirm(rubric) {
  confirmEl.innerHTML = "";
  const head = document.createElement("p");
  head.className = "lbl";
  head.textContent = "راجِع المعايير قبل الاعتماد — القرار لك:";
  confirmEl.appendChild(head);

  const list = document.createElement("ul");
  list.className = "criteria";
  for (const r of rubric.requirements) {
    const item = document.createElement("li");
    const bdi = document.createElement("bdi");
    bdi.textContent = r.text; // textContent, never innerHTML — XSS-safe
    item.appendChild(bdi);
    list.appendChild(item);
  }
  confirmEl.appendChild(list);

  const reqById = Object.fromEntries(rubric.requirements.map((r) => [r.id, r]));
  const approve = document.createElement("button");
  approve.type = "button";
  approve.className = "primary";
  approve.textContent = "اعتمد المعايير وحلّل";
  approve.addEventListener("click", () => approveAndAnalyze(rubric.version, reqById));
  confirmEl.appendChild(approve);
}

// Step 2: the human approves (the INV-8 gate) and the CV is scored against the approved version.
async function approveAndAnalyze(version, reqById) {
  resultEl.hidden = false;
  resultEl.innerHTML = "<p class='muted'>يقرأ السيرة…</p>";
  try {
    const approved = await postJson("/rubric/" + version + "/approve");
    if (!approved.ok) {
      resultEl.innerHTML = "<p class='review'>تعذّر الاعتماد.</p>";
      return;
    }
    const body = {
      cv_id: "cv-" + Date.now(),
      filename: "cv.txt",
      content: cvEl.value,
      rubric_version: version,
    };
    const resp = await postJson("/analyze", body);
    if (!resp.ok) {
      resultEl.innerHTML = "<p class='review'>تعذّر التحليل.</p>";
      return;
    }
    render(await resp.json(), reqById);
  } catch (err) {
    resultEl.innerHTML = "<p class='review'>خطأ في الاتصال المحلي.</p>";
  }
}

function render(card, reqById) {
  resultEl.innerHTML = "";

  // The ethics before the number: the review banner comes first.
  if (card.needs_review) {
    const banner = document.createElement("div");
    banner.className = "banner";
    banner.textContent = "تحتاج مراجعة بشرية — لا تعتمد على الرقم وحده.";
    resultEl.appendChild(banner);
  }

  // Evidence-first: the per-requirement judgments are the hero.
  const list = document.createElement("div");
  list.className = "scored";
  for (const s of card.scored) {
    const item = document.createElement("div");
    item.className = "scored-item";

    const head = document.createElement("div");
    head.className = "scored-head";
    const label = document.createElement("span");
    label.className = "req-label";
    const known = reqById[s.requirement_id];
    label.textContent = known ? known.text : s.requirement_id;
    head.append(label, chip(s.verdict));

    item.appendChild(head);
    if (s.evidence.length) {
      const evLabel = document.createElement("div");
      evLabel.className = "evidence-label";
      evLabel.textContent = "الدليل (ادّعاء المرشّح):";
      item.appendChild(evLabel);
      for (const quote of s.evidence) {
        const q = document.createElement("blockquote");
        q.className = "quote";
        const bdi = document.createElement("bdi");
        bdi.textContent = quote; // textContent, never innerHTML — XSS-safe
        q.appendChild(bdi);
        item.appendChild(q);
      }
    } else {
      const none = document.createElement("div");
      none.className = "evidence";
      none.textContent = "لا دليل مربوط";
      item.appendChild(none);
    }
    list.appendChild(item);
  }
  resultEl.appendChild(list);

  // The number, deliberately secondary, with its context.
  const coverage = document.createElement("p");
  coverage.className = "coverage";
  coverage.textContent =
    card.coverage.percent === null
      ? "غير كافٍ للتقييم — راجِع يدويًا."
      : "تغطية المتطلبات: " +
        card.coverage.percent +
        "% · " +
        card.coverage.assessed +
        " مُقيَّم، " +
        card.coverage.unassessable +
        " غير قابل للتقييم";
  resultEl.appendChild(coverage);
}

document.getElementById("prepare").addEventListener("click", prepare);
