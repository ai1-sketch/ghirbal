"use strict";

const CSRF_TOKEN = document.querySelector('meta[name="csrf-token"]').content;

const mustsEl = document.getElementById("musts");
const cvsEl = document.getElementById("cvs");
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

function chip(cls, text) {
  const span = document.createElement("span");
  span.className = "chip " + cls;
  span.textContent = text;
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

  const approve = document.createElement("button");
  approve.type = "button";
  approve.className = "primary";
  approve.textContent = "اعتمد المعايير وحلّل السِّيَر";
  approve.addEventListener("click", () => approveAndAnalyze(rubric.version));
  confirmEl.appendChild(approve);
}

function readFiles(fileList) {
  return Promise.all(
    Array.from(fileList).map(
      (file, idx) =>
        new Promise((resolve) => {
          const reader = new FileReader();
          reader.onload = () =>
            resolve({ cv_id: file.name + "#" + idx, filename: file.name, content: reader.result });
          reader.onerror = () => resolve({ cv_id: file.name + "#" + idx, filename: file.name, content: "" });
          reader.readAsText(file);
        }),
    ),
  );
}

// Step 2: the human approves (the INV-8 gate), then the whole batch is scored unattended.
async function approveAndAnalyze(version) {
  resultEl.hidden = false;
  const cvs = await readFiles(cvsEl.files);
  if (!cvs.length) {
    resultEl.innerHTML = "<p class='review'>اختر ملف سيرة واحدًا على الأقل.</p>";
    return;
  }
  resultEl.innerHTML = "<p class='muted'>يعتمد المعايير…</p>";
  try {
    const approved = await postJson("/rubric/" + version + "/approve");
    if (!approved.ok) {
      resultEl.innerHTML = "<p class='review'>تعذّر الاعتماد.</p>";
      return;
    }
    const start = await postJson("/batch", { rubric_version: version, cvs: cvs });
    if (!start.ok) {
      resultEl.innerHTML = "<p class='review'>تعذّر بدء الفرز.</p>";
      return;
    }
    const items = await pollBatch((await start.json()).job_id);
    if (items) renderResults(items); // null → poll ended on an error, message already shown
  } catch (err) {
    resultEl.innerHTML = "<p class='review'>خطأ في الاتصال المحلي.</p>";
  }
}

async function pollBatch(jobId) {
  for (;;) {
    const resp = await fetch("/batch/" + jobId);
    if (!resp.ok) {
      // the job is gone (e.g. server restarted) — never spin forever (INV-4)
      resultEl.innerHTML = "<p class='review'>تعذّرت متابعة الفرز.</p>";
      return null;
    }
    const st = await resp.json();
    if (st.status === "done") return st.items;
    if (st.status !== "running") {
      // any terminal-but-not-done state ("failed") stops the poll — no silent hang (INV-4)
      resultEl.innerHTML = "<p class='review'>تعذّر إكمال الفرز.</p>";
      return null;
    }
    resultEl.innerHTML =
      "<p class='muted'>يقرأ السِّيَر… " + st.done + " من " + st.total + "</p>";
    await new Promise((r) => setTimeout(r, 300));
  }
}

// Three sections in human-priority order: a mandatory-requirement gap first, then anything needing a
// look (unreadable CVs live here under a distinct chip), then the clean fits. The bands come from the
// server (BatchItemOut.band, ADR-0017) so the client never re-derives them. Every candidate lands in
// exactly one section — nobody is hidden (INV-5). Renders straight from the poll payload — no fetch.
const SECTIONS = [
  { title: "نقص في متطلب إلزامي", cls: "band-gap", bands: ["must_have_gap"] },
  { title: "بحاجة مراجعة", cls: "band-review", bands: ["needs_review", "unreadable"] },
  { title: "مطابقة قوية", cls: "band-strong", bands: ["strong"] },
];

function renderResults(items) {
  resultEl.innerHTML = "";
  const head = document.createElement("p");
  head.className = "lbl";
  head.textContent = "النتائج (" + items.length + " مرشّح) — كل مرشّح ظاهر، القرار لك:";
  resultEl.appendChild(head);
  for (const section of SECTIONS) {
    const rows = items.filter((it) => section.bands.includes(it.band)).sort(byPercentDesc);
    resultEl.appendChild(renderBand(section, rows));
  }
}

function renderBand(section, rows) {
  const box = document.createElement("section");
  box.className = "band " + section.cls;
  const h = document.createElement("p");
  h.className = "band-head";
  const title = document.createElement("span");
  title.textContent = section.title;
  const count = document.createElement("span");
  count.className = "band-count";
  count.textContent = "(" + rows.length + ")"; // empty bands still show a 0 — honest (INV-5)
  h.appendChild(title);
  h.appendChild(count);
  box.appendChild(h);
  if (!rows.length) {
    const empty = document.createElement("p");
    empty.className = "band-empty";
    empty.textContent = "لا أحد في هذه الفئة";
    box.appendChild(empty);
    return box;
  }
  for (const item of rows) box.appendChild(candidateRow(item));
  return box;
}

function candidateRow(item) {
  const row = document.createElement("div");
  row.className = "cv-row";
  const name = document.createElement("span");
  name.className = "cv-name";
  const bdi = document.createElement("bdi");
  bdi.textContent = item.filename; // textContent, never innerHTML — XSS-safe
  name.appendChild(bdi);
  row.appendChild(name);
  if (item.error) {
    row.appendChild(chip("v-unassessable", "تعذّرت القراءة"));
    return row;
  }
  const pct = document.createElement("span");
  pct.className = "cv-pct";
  const p = item.summary ? item.summary.percent : null;
  // "—" only for a null percent (fail-closed); a real 0% stays "0%" — never coalesce either way (INV-4).
  pct.textContent = p === null || p === undefined ? "—" : p + "%";
  row.appendChild(pct);
  return row;
}

// Sort a band by coverage descending; a null/unreadable percent sorts last.
function byPercentDesc(a, b) {
  const pa = a.summary && a.summary.percent !== null ? a.summary.percent : -1;
  const pb = b.summary && b.summary.percent !== null ? b.summary.percent : -1;
  return pb - pa;
}

document.getElementById("prepare").addEventListener("click", prepare);
