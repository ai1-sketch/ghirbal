// Click-to-expand evidence (INV-3). A scored row reveals each requirement's verdict + the applicant's
// OWN anchored quotes, fetched lazily on first open (one request per row a human reads, never N+1).

import { getJson } from "./api.js";
import { chip } from "./dom.js";
import { rubricById } from "./state.js";
import { EVIDENCE_FAILED, LOADING_EVIDENCE, VERDICT_AR } from "./vocab.js";

// Turn a scored row into an expandable one: a caret + a lazily-loaded detail panel.
export function attachEvidence(item, wrap, row) {
  const caret = document.createElement("span");
  caret.className = "caret";
  caret.textContent = "◂"; // RTL: a collapsed disclosure points toward the reading direction (left)
  row.appendChild(caret);
  row.classList.add("expandable");
  const detail = document.createElement("div");
  detail.className = "cv-detail";
  detail.hidden = true;
  wrap.appendChild(detail);
  // Keyboard-operable, not mouse-only (R-I18N-1): the expand row IS a button — focusable, toggled by
  // Enter/Space, with its open state announced to assistive tech via aria-expanded.
  row.tabIndex = 0;
  row.setAttribute("role", "button");
  row.setAttribute("aria-expanded", "false");
  const toggle = () => toggleDetail(item, row, detail, caret);
  row.addEventListener("click", toggle);
  row.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault(); // Space would otherwise scroll the page
      toggle();
    }
  });
}

async function toggleDetail(item, row, detail, caret) {
  const opening = detail.hidden;
  detail.hidden = !opening;
  row.classList.toggle("open", opening);
  row.setAttribute("aria-expanded", String(opening));
  caret.textContent = opening ? "▾" : "◂"; // open points down; collapsed points left (RTL)
  if (opening && !detail.dataset.loaded) await loadEvidence(item, detail);
}

async function loadEvidence(item, detail) {
  detail.dataset.loaded = "1"; // set before the await so a fast double-click can't double-fetch
  detail.textContent = LOADING_EVIDENCE;
  try {
    const resp = await getJson("/scorecard/" + item.scorecard_id);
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
    err.textContent = EVIDENCE_FAILED;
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
