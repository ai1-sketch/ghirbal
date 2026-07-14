// The 3-band roster. Bands come from the server (BatchItemOut.band, ADR-0017); the client only buckets
// by the string into visible sections and renders from the poll payload — no per-candidate fetch.

import { chip, resultEl } from "./dom.js";
import { SECTIONS } from "./vocab.js";
import { rowsForSection } from "./bands.js";
import { attachEvidence } from "./evidence.js";
import { exportCsv } from "./export.js";

export function renderResults(items) {
  resultEl.innerHTML = "";
  const head = document.createElement("p");
  head.className = "lbl";
  head.textContent = "النتائج (" + items.length + " مرشّح) — كل مرشّح ظاهر، القرار لك:";
  resultEl.appendChild(head);
  resultEl.appendChild(exportBar(items));
  for (const section of SECTIONS) {
    resultEl.appendChild(renderBand(section, rowsForSection(items, section)));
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

  attachEvidence(item, wrap, row); // evidence-first: the row expands to verdicts + the CV's own quotes
  return wrap;
}
