"use strict";

const CSRF_TOKEN = document.querySelector('meta[name="csrf-token"]').content;
const CATEGORIES = [["must_have", "إلزامي"], ["nice_to_have", "مفضّل"]];
const VERDICT_LABELS = {
  supported: "متحقّق",
  partial: "جزئي",
  unsupported: "غير متحقّق",
  contradicted: "متناقض",
  unassessable: "غير قابل للتقييم",
};

const reqsEl = document.getElementById("reqs");
const resultEl = document.getElementById("result");
let reqCount = 0;

function addReq(text) {
  reqCount += 1;
  const id = "r" + reqCount;
  const row = document.createElement("div");
  row.className = "req-row";
  row.dataset.id = id;

  const input = document.createElement("input");
  input.type = "text";
  input.className = "req-text";
  input.placeholder = "نص المتطلب (مثلاً: خبرة 5 سنوات Python)";
  input.value = text || "";

  const select = document.createElement("select");
  select.className = "req-cat";
  for (const [value, label] of CATEGORIES) {
    const opt = document.createElement("option");
    opt.value = value;
    opt.textContent = label;
    select.appendChild(opt);
  }

  const del = document.createElement("button");
  del.type = "button";
  del.className = "req-del";
  del.textContent = "×";
  del.addEventListener("click", () => row.remove());

  row.append(input, select, del);
  reqsEl.appendChild(row);
}

function collectRequirements() {
  const rows = Array.from(reqsEl.querySelectorAll(".req-row"));
  return rows
    .map((row) => ({
      id: row.dataset.id,
      text: row.querySelector(".req-text").value.trim(),
      category: row.querySelector(".req-cat").value,
      weight: 1.0,
    }))
    .filter((r) => r.text.length > 0);
}

function chip(verdict) {
  const span = document.createElement("span");
  span.className = "chip v-" + verdict;
  span.textContent = VERDICT_LABELS[verdict] || verdict;
  return span;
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
      const label = document.createElement("div");
      label.className = "evidence-label";
      label.textContent = "الدليل (ادّعاء المرشّح):";
      item.appendChild(label);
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

async function analyze() {
  const requirements = collectRequirements();
  const body = {
    cv_id: "cv-" + Date.now(),
    filename: "cv.txt",
    content: document.getElementById("cv").value,
    rubric: {
      requirements: requirements,
      version: "v1",
      approved: document.getElementById("approved").checked,
    },
  };

  resultEl.hidden = false;
  resultEl.innerHTML = "<p class='muted'>يقرأ السيرة…</p>";

  try {
    const response = await fetch("/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
      body: JSON.stringify(body),
    });
    if (response.status === 422) {
      resultEl.innerHTML = "<p class='review'>يجب اعتماد المعايير أولًا.</p>";
      return;
    }
    if (!response.ok) {
      resultEl.innerHTML = "<p class='review'>تعذّر التحليل.</p>";
      return;
    }
    const card = await response.json();
    const reqById = Object.fromEntries(requirements.map((r) => [r.id, r]));
    render(card, reqById);
  } catch (err) {
    resultEl.innerHTML = "<p class='review'>خطأ في الاتصال المحلي.</p>";
  }
}

document.getElementById("add").addEventListener("click", () => addReq(""));
document.getElementById("analyze").addEventListener("click", analyze);
addReq("خبرة في Python");
