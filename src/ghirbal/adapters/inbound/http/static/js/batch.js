// The scoring side of the wizard, split so the flow can approve, quick-test one CV, then run the whole
// batch as separate steps (ADR-0024). The poller fails closed — a gone/failed job stops it, never a
// silent forever-spin (INV-4).

import { getJson, postJson } from "./api.js";
import { bytesToB64 } from "./b64.js";
import { maxBatchCvs } from "./config.js";
import { cvsEl, resultEl } from "./dom.js";
import { renderFailure, renderResults } from "./results.js";
import { batchCapMessage, overBatchCap, readFilesSequential } from "./upload.js";

// The ONE INV-8 approval call — the only way a stored rubric becomes scorable (ADR-0016). Returns ok.
export async function approveRubric(version) {
  const resp = await postJson("/rubric/" + version + "/approve");
  return resp.ok;
}

// Score a SINGLE uploaded CV (the quick-test preview, ADR-0024). Returns the scorecard object or null.
// Reuses the same one-file read + exactly-one-source payload as the batch; determinism means this
// result equals the one the CV gets in the full run.
export async function analyzeOne(file, version) {
  const cv = await readOne(file, 0);
  const resp = await postJson("/analyze", { ...cv, rubric_version: version });
  return resp.ok ? await resp.json() : null;
}

// Score the WHOLE selection against an ALREADY-approved rubric, then render the roster. Approval
// happened earlier in the wizard (criteria review), so this path only reads + batches + polls.
//
// `isCurrent()` is the controller's generation guard (main.js `gen`) and is REQUIRED — no default, so
// a future caller can't silently lose the drop-stale protection (a default of () => true would fail
// OPEN). Since retry/restart made this path re-entrant, an ABANDONED run's late poll must NOT paint
// over the current roster: every write after an await is dropped once a newer action (restart / a
// fresh run) superseded us. The "starting" clear is the FIRST line — before any await — so a prior
// failure's buttons can't be re-clicked while the file read is in flight.
export async function analyzeAll(version, isCurrent) {
  resultEl.hidden = false;
  resultEl.innerHTML = "<p class='muted'>يبدأ التحليل…</p>";
  const files = cvsEl.files || [];
  const max = maxBatchCvs();
  if (overBatchCap(files.length, max)) {
    // Deterministic: re-running the same over-cap selection just re-fails — no retry, only start-over.
    renderFailure(batchCapMessage(files.length, max), { retryable: false });
    return;
  }
  const cvs = await readFiles(files);
  if (!isCurrent()) return; // superseded during the file read — drop, paint nothing
  if (!cvs.length) {
    renderFailure("اختر ملف سيرة واحدًا على الأقل.", { retryable: false });
    return;
  }
  try {
    const start = await postJson("/batch", { rubric_version: version, cvs: cvs });
    if (!isCurrent()) return;
    if (!start.ok) {
      // A 413 means the batch's total bytes exceeded the server body budget even though the file COUNT
      // was within the cap (many large scans) — name the real cause, not a generic error. A 413 is
      // deterministic for this selection, so no retry; any other start error may be transient.
      const msg =
        start.status === 413
          ? "حجم الملفات مجتمعةً كبير جدًا — قلّل عدد الملفات أو اختر ملفات أصغر."
          : "تعذّر بدء الفرز.";
      renderFailure(msg, { retryable: start.status !== 413 });
      return;
    }
    const items = await pollBatch((await start.json()).job_id, isCurrent);
    if (items && isCurrent()) renderResults(items); // null → poll ended on an error/superseded
  } catch {
    if (isCurrent()) renderFailure("خطأ في الاتصال المحلي.");
  }
}

// Read the selection ONE FILE AT A TIME (upload.js), so we never hold every file's bytes in memory at
// once — the memory-safety the naive Promise.all(map(read)) lacked (founder-flagged).
function readFiles(fileList) {
  return readFilesSequential(Array.from(fileList), readOne);
}

// EVERY file goes to the server as raw BYTES (content_b64) — never FileReader.readAsText(). readAsText
// assumes UTF-8 and SILENTLY substitutes U+FFFD, so an Arabic CV saved by Notepad as "ANSI" (cp1256)
// arrived as pure "" garbage and scored ~0% with no error — a silent wrong score on exactly our users'
// CVs (ADR-0026). The SERVER is the single decoder (BOM → UTF-8 → legacy code page → fail closed), so
// the same bytes are read the same way whatever the browser thinks. A read error sends b"" — a visible
// review row, never a silent score (INV-4/5).
function readOne(file, idx) {
  const base = { cv_id: file.name + "#" + idx, filename: file.name };
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onload = () => resolve({ ...base, content_b64: bytesToB64(new Uint8Array(reader.result)) });
    reader.onerror = () => resolve({ ...base, content_b64: "" });
    reader.readAsArrayBuffer(file);
  });
}

async function pollBatch(jobId, isCurrent) {
  for (;;) {
    if (!isCurrent()) return null; // an abandoned run's poll stops writing the moment it's superseded
    const resp = await getJson("/batch/" + jobId);
    if (!isCurrent()) return null;
    if (!resp.ok) {
      renderFailure("تعذّرت متابعة الفرز."); // job gone — never spin, never dead-end (INV-4/5)
      return null;
    }
    const st = await resp.json();
    if (!isCurrent()) return null; // superseded during resp.json() — don't paint a stale frame
    if (st.status === "done") return st.items;
    if (st.status !== "running") {
      // any terminal-but-not-done state ("failed") stops the poll — no silent hang (INV-4)
      renderFailure("تعذّر إكمال الفرز.");
      return null;
    }
    resultEl.innerHTML = "<p class='muted'>يقرأ السِّيَر… " + st.done + " من " + st.total + "</p>";
    await new Promise((r) => setTimeout(r, 300));
  }
}
