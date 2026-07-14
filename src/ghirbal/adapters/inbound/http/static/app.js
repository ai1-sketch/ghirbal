"use strict";

const CSRF_TOKEN = document.querySelector('meta[name="csrf-token"]').content;

const mustsEl = document.getElementById("musts");
const cvsEl = document.getElementById("cvs");
const confirmEl = document.getElementById("confirm");
const resultEl = document.getElementById("result");

// The approved criteria, id -> human text, so the evidence panel labels each requirement (not "R1").
// Populated from the rubric the human just approved; scoring is against that same version.
let rubricById = {};

const VERDICT_AR = {
  supported: "مؤيَّد",
  partial: "جزئي",
  unsupported: "غير مؤيَّد",
  contradicted: "متعارض",
  unassessable: "غير قابل للتقييم",
};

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

// The one human gate (INV-8): the recruiter reviews a NAMED rubric grouped by category and approves
// it deliberately. Never auto-advances; "عدّل" returns to the form to change the criteria or files.
function renderConfirm(rubric) {
  confirmEl.innerHTML = "";
  rubricById = {};
  for (const r of rubric.requirements) rubricById[r.id] = r.text; // labels for the evidence panel (S3)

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
  const GROUPS = [
    { key: "must_have", title: "إلزامي", must: true },
    { key: "nice_to_have", title: "مفضّل", must: false },
  ];
  for (const g of GROUPS) {
    const reqs = rubric.requirements.filter((r) => r.category === g.key);
    if (reqs.length) confirmEl.appendChild(renderCriteriaGroup(g, reqs));
  }

  const trust = document.createElement("p");
  trust.className = "confirm-trust";
  trust.textContent = "لن يُرفض أحد تلقائيًا — القرار النهائي لك.";
  confirmEl.appendChild(trust);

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
  approve.addEventListener("click", () => approveAndAnalyze(rubric.version));
  actions.appendChild(edit);
  actions.appendChild(approve);
  confirmEl.appendChild(actions);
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
  resultEl.appendChild(exportBar(items));
  for (const section of SECTIONS) {
    const rows = items.filter((it) => section.bands.includes(it.band)).sort(byPercentDesc);
    resultEl.appendChild(renderBand(section, rows));
  }
}

// Offered only here — i.e. only on a completed job. The export is the WHOLE roster, never a shortlist.
function exportBar(items) {
  const bar = document.createElement("div");
  bar.className = "export-bar";
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "export-btn";
  btn.textContent = "تصدير القائمة كاملة (CSV)";
  const status = document.createElement("span");
  status.className = "export-status muted";
  btn.addEventListener("click", () => exportCsv(items, status));
  bar.appendChild(btn);
  bar.appendChild(status);
  return bar;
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
  const wrap = document.createElement("div");
  wrap.className = "cv-item";
  const row = document.createElement("div");
  row.className = "cv-row";
  const name = document.createElement("span");
  name.className = "cv-name";
  const bdi = document.createElement("bdi");
  bdi.textContent = item.filename; // textContent, never innerHTML — XSS-safe
  name.appendChild(bdi);
  row.appendChild(name);
  wrap.appendChild(row);

  if (item.error || !item.scorecard_id) {
    row.appendChild(chip("v-unassessable", "تعذّرت القراءة"));
    return wrap;
  }

  const pct = document.createElement("span");
  pct.className = "cv-pct";
  const p = item.summary ? item.summary.percent : null;
  // "—" only for a null percent (fail-closed); a real 0% stays "0%" — never coalesce either way (INV-4).
  pct.textContent = p === null || p === undefined ? "—" : p + "%";
  row.appendChild(pct);

  // Evidence-first: the row expands to the per-requirement verdicts + the applicant's own quotes.
  // Fetched lazily on first open — one request per row a human actually reads, never N+1 (ADR-0017).
  const caret = document.createElement("span");
  caret.className = "caret";
  caret.textContent = "▸";
  row.appendChild(caret);
  row.classList.add("expandable");
  const detail = document.createElement("div");
  detail.className = "cv-detail";
  detail.hidden = true;
  wrap.appendChild(detail);
  row.addEventListener("click", () => toggleDetail(item, row, detail, caret));
  return wrap;
}

async function toggleDetail(item, row, detail, caret) {
  const opening = detail.hidden;
  detail.hidden = !opening;
  row.classList.toggle("open", opening);
  caret.textContent = opening ? "▾" : "▸";
  if (opening && !detail.dataset.loaded) await loadEvidence(item, detail);
}

async function loadEvidence(item, detail) {
  detail.dataset.loaded = "1"; // set before the await so a fast double-click can't double-fetch
  detail.textContent = "يقرأ الأدلّة…";
  try {
    const resp = await fetch("/scorecard/" + item.scorecard_id);
    if (!resp.ok) throw new Error("scorecard unreadable");
    const card = await resp.json();
    detail.textContent = "";
    detail.appendChild(renderEvidence(card));
  } catch {
    // one unreadable scorecard affects only THIS row's panel — the roster is untouched (INV-5)
    detail.dataset.loaded = ""; // allow a retry on the next open
    detail.textContent = "";
    const err = document.createElement("p");
    err.className = "review";
    err.textContent = "تعذّرت قراءة الأدلّة.";
    detail.appendChild(err);
  }
}

function renderEvidence(card) {
  const list = document.createElement("div");
  list.className = "scored";
  for (const s of card.scored) {
    const box = document.createElement("div");
    box.className = "scored-item";
    const head = document.createElement("div");
    head.className = "scored-head";
    const label = document.createElement("span");
    label.className = "req-label";
    const lbdi = document.createElement("bdi");
    lbdi.textContent = rubricById[s.requirement_id] || s.requirement_id; // text, fall back to id
    label.appendChild(lbdi);
    head.appendChild(label);
    head.appendChild(chip("v-" + s.verdict, VERDICT_AR[s.verdict] || s.verdict));
    box.appendChild(head);
    for (const quote of s.evidence) {
      const q = document.createElement("p");
      q.className = "quote";
      const qbdi = document.createElement("bdi");
      qbdi.textContent = quote; // the applicant's own CV text — textContent, never innerHTML (INV-3)
      q.appendChild(qbdi);
      box.appendChild(q);
    }
    list.appendChild(box);
  }
  return list;
}

// Sort a band by coverage descending; a null/unreadable percent sorts last.
function byPercentDesc(a, b) {
  const pa = a.summary && a.summary.percent !== null ? a.summary.percent : -1;
  const pb = b.summary && b.summary.percent !== null ? b.summary.percent : -1;
  return pb - pa;
}

// ---- full-roster CSV export (client-side, offline — INV-1) ----
const CSV_HEADERS = ["الملف", "المعرّف", "الفئة", "التغطية", "بحاجة مراجعة", "نقص إلزامي", "ملاحظة"];
const BAND_AR = {
  must_have_gap: "نقص في متطلب إلزامي",
  needs_review: "بحاجة مراجعة",
  unreadable: "غير مقروء",
  strong: "مطابقة قوية",
};

// One cell: neutralize a spreadsheet formula/DDE first (a filename is attacker-influenced, INV-7),
// THEN apply RFC-4180 quoting. Order matters — guarding after quoting would hide the leading char.
function csvCell(value) {
  let s = value === null || value === undefined ? "" : String(value);
  if (/^[=+\-@\t\r]/.test(s)) s = "'" + s;
  if (/[",\n\r]/.test(s)) s = '"' + s.replace(/"/g, '""') + '"';
  return s;
}

function toCsv(items) {
  const lines = [CSV_HEADERS.map(csvCell).join(",")];
  for (const it of items) {
    const s = it.summary;
    const pct = s && s.percent !== null && s.percent !== undefined ? s.percent + "%" : "";
    lines.push(
      [
        it.filename,
        it.cv_id,
        BAND_AR[it.band] || it.band,
        pct, // blank for a null/unreadable coverage — never 0 (INV-4)
        s ? (s.needs_review ? "نعم" : "لا") : "",
        s ? (s.must_have_gap ? "نعم" : "لا") : "",
        it.error || "",
      ].map(csvCell).join(","),
    );
  }
  // Exactly one row per candidate — the export can never trim the roster (INV-5).
  if (lines.length - 1 !== items.length) throw new Error("export row count mismatch");
  return lines.join("\r\n");
}

function exportCsv(items, status) {
  let csv;
  try {
    csv = toCsv(items);
  } catch {
    status.textContent = "تعذّر التصدير.";
    return;
  }
  // A UTF-8 BOM so Excel renders the Arabic correctly; a Blob, never a network call (INV-1).
  const blob = new Blob(["\uFEFF" + csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "ghirbal-results.csv";
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  status.textContent = "صُدِّرت " + items.length + " من " + items.length + " — القائمة كاملة.";
}

document.getElementById("prepare").addEventListener("click", prepare);
