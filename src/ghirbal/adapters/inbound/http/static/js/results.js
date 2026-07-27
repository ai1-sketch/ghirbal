// The 3-band roster. Bands come from the server (BatchItemOut.band, ADR-0017); the client only buckets
// by the string into visible sections and renders from the poll payload — no per-candidate fetch.

import { announce, button, chip, resultEl } from "./dom.js";
import {
  BAND_EMPTY,
  ERROR_AR,
  EXPORT_LABEL,
  RETRY_LABEL,
  RUNNING_TITLE,
  RUN_STARTING,
  SECTIONS,
  START_OVER_LABEL,
  STOPPING_LABEL,
  STOP_LABEL,
  completedNotice,
  percentText,
  progressText,
  resultsHeader,
} from "./vocab.js";
import { rowsForSection } from "./bands.js";
import { attachEvidence } from "./evidence.js";
import { exportCsv } from "./export.js";

// The RUNNING screen (F013): a live progress line the poller updates each tick, PLUS the two controls
// a long run needs — stop (cooperative cancel) and start-over (abandon + reset the whole wizard). Built
// ONCE (not re-innerHTML'd each tick, which would wipe the buttons); returns a setter the poller calls
// to update just the count. onStop/onRestart carry the behavior (jobId/controller live in batch.js).
// Focus moves to the heading because the click that started the run hid its own screen — without this,
// focus would drop to <body> (F038).
export function renderRunning({ onStop, onRestart }) {
  resultEl.hidden = false;
  resultEl.innerHTML = "";
  const head = document.createElement("h2");
  head.className = "lbl roster-head";
  head.tabIndex = -1;
  head.textContent = RUNNING_TITLE;
  const prog = document.createElement("p");
  prog.className = "muted";
  prog.textContent = RUN_STARTING;
  const nav = document.createElement("div");
  nav.className = "wizard-nav";
  const restart = button(START_OVER_LABEL, "secondary", "run-restart");
  const stop = button(STOP_LABEL, "secondary", "run-stop");
  restart.addEventListener("click", onRestart);
  stop.addEventListener("click", () => {
    stop.disabled = true; // cancel is cooperative; the poller flips to the partial roster shortly
    stop.textContent = STOPPING_LABEL;
    onStop();
  });
  nav.append(restart, stop);
  resultEl.append(head, prog, nav);
  head.focus();
  return (done, total) => {
    prog.textContent = progressText(done, total);
  };
}

// Render the roster. `notice` (optional) is an aggregate banner ABOVE the roster: a neutral note when
// the run was stopped, or an `alert` when the model server died mid-batch (F013/F036). The happy path
// no longer dead-ends — a start-over control always closes the roster (F078). Focus + a polite
// announcement land on completion so assistive tech is not silent (F038).
export function renderResults(items, { notice = "", alert = false } = {}) {
  resultEl.hidden = false;
  resultEl.innerHTML = "";
  if (notice) resultEl.appendChild(banner(notice, alert));
  const head = document.createElement("h2");
  head.className = "lbl roster-head";
  head.tabIndex = -1;
  head.textContent = resultsHeader(items.length);
  resultEl.appendChild(head);
  resultEl.appendChild(exportBar(items));
  for (const section of SECTIONS) {
    resultEl.appendChild(renderBand(section, rowsForSection(items, section)));
  }
  resultEl.appendChild(restartBar()); // start the next screening without a page reload (F078)
  head.focus();
  announce(notice || completedNotice(items.length));
}

// Offered only here — i.e. only on a completed job. The export is the WHOLE roster, never a shortlist.
function exportBar(items) {
  const bar = document.createElement("div");
  bar.className = "export-bar";
  const btn = button(EXPORT_LABEL, "export-btn");
  const status = document.createElement("span");
  status.className = "export-status muted";
  btn.addEventListener("click", () => exportCsv(items, status));
  bar.appendChild(btn);
  bar.appendChild(status);
  return bar;
}

// An aggregate banner above the roster: `.banner-alert` (red) for a model-down failure, `.banner-note`
// (amber) for a user-initiated stop. textContent, never innerHTML, so it can carry no markup.
function banner(msg, alert) {
  const p = document.createElement("p");
  p.className = "banner " + (alert ? "banner-alert" : "banner-note");
  p.textContent = msg;
  return p;
}

// The one always-present way forward from the roster (F078): id "result-restart" is wired by delegation
// on #result in the controller, which clears the file input and dispatches the reducer's `restart`.
function restartBar() {
  const nav = document.createElement("div");
  nav.className = "wizard-nav";
  nav.appendChild(button(START_OVER_LABEL, "secondary", "result-restart"));
  return nav;
}

// A batch failure must never dead-end the wizard (INV-5): show the reason PLUS a way forward. The
// controller wires the two ids by delegation on #result. "أعد المحاولة" re-runs the batch (rubric
// still approved, files still selected) — offered ONLY when a retry could succeed; a deterministic
// failure (over the count/size cap, or a stale session) omits it, since re-running just re-fails.
// "ابدأ من جديد" always resets to the upload screen. Focus + announce the message so assistive tech is
// not silent and focus doesn't drop to <body> on the transition (F038). textContent, never innerHTML.
export function renderFailure(msg, { retryable = true } = {}) {
  resultEl.hidden = false;
  resultEl.innerHTML = "";
  const p = document.createElement("p");
  p.className = "review";
  p.tabIndex = -1;
  p.textContent = msg;
  const nav = document.createElement("div");
  nav.className = "wizard-nav";
  nav.appendChild(button(START_OVER_LABEL, "secondary", "result-restart"));
  if (retryable) nav.appendChild(button(RETRY_LABEL, "primary", "result-retry"));
  resultEl.append(p, nav);
  p.focus();
  announce(msg);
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
    empty.textContent = BAND_EMPTY;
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
    // Honest per-cause label (F036): a storage/timeout/model-down row must NOT read as "could not read
    // the CV" — that would send the recruiter to re-save the file when the fault is the backend. An
    // unknown/absent token falls back to the generic "could not evaluate", never a wrong specific cause.
    row.appendChild(chip("v-unassessable", ERROR_AR[item.error] || ERROR_AR.other));
    return wrap;
  }

  const pct = document.createElement("span");
  pct.className = "cv-pct";
  // "—" only for a null percent (fail-closed); a real 0% stays "0%" — never coalesce either way (INV-4).
  pct.textContent = percentText(item.summary ? item.summary.percent : null, "—");
  row.appendChild(pct);

  attachEvidence(item, wrap, row); // evidence-first: the row expands to verdicts + the CV's own quotes
  return wrap;
}
