// Step 2: after the human approves (INV-8), the whole batch is scored unattended and polled. The
// poller fails closed — a gone/failed job stops it, never a silent forever-spin (INV-4).

import { postJson } from "./api.js";
import { bytesToB64 } from "./b64.js";
import { maxBatchCvs } from "./config.js";
import { cvsEl, resultEl } from "./dom.js";
import { renderResults } from "./results.js";
import { batchCapMessage, overBatchCap, readFilesSequential } from "./upload.js";

export async function approveAndAnalyze(version) {
  resultEl.hidden = false;
  const files = cvsEl.files || [];
  // Defensive re-check of the cap BEFORE reading a single byte (prepare() already gated it, but this
  // path must never read an over-cap selection into memory nor send it — red-team F/upload).
  const max = maxBatchCvs();
  if (overBatchCap(files.length, max)) {
    resultEl.innerHTML = "<p class='review'>" + batchCapMessage(files.length, max) + "</p>";
    return;
  }
  const cvs = await readFiles(files);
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
      // A 413 means the batch's total bytes exceeded the server body budget even though the file
      // COUNT was within the cap (many large scans) — name the real cause instead of a generic error.
      const msg =
        start.status === 413
          ? "حجم الملفات مجتمعةً كبير جدًا — قلّل عدد الملفات أو اختر ملفات أصغر."
          : "تعذّر بدء الفرز.";
      resultEl.innerHTML = "<p class='review'>" + msg + "</p>";
      return;
    }
    const items = await pollBatch((await start.json()).job_id);
    if (items) renderResults(items); // null → poll ended on an error, message already shown
  } catch {
    resultEl.innerHTML = "<p class='review'>خطأ في الاتصال المحلي.</p>";
  }
}

// Read the selection ONE FILE AT A TIME (upload.js), so we never hold every file's bytes in memory
// at once — the memory-safety the naive Promise.all(map(read)) lacked (founder-flagged).
function readFiles(fileList) {
  return readFilesSequential(Array.from(fileList), readOne);
}

// .txt/.md go as text (content); .pdf/.docx go as base64 bytes (content_b64) — exactly one, per the
// server DTO. A read error sends the empty variant, which becomes a visible review row (INV-4/5).
function readOne(file, idx) {
  const base = { cv_id: file.name + "#" + idx, filename: file.name };
  const binary = /\.(pdf|docx)$/i.test(file.name);
  return new Promise((resolve) => {
    const reader = new FileReader();
    if (binary) {
      reader.onload = () => resolve({ ...base, content_b64: bytesToB64(new Uint8Array(reader.result)) });
      reader.onerror = () => resolve({ ...base, content_b64: "" });
      reader.readAsArrayBuffer(file);
    } else {
      reader.onload = () => resolve({ ...base, content: reader.result });
      reader.onerror = () => resolve({ ...base, content: "" });
      reader.readAsText(file);
    }
  });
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
    resultEl.innerHTML = "<p class='muted'>يقرأ السِّيَر… " + st.done + " من " + st.total + "</p>";
    await new Promise((r) => setTimeout(r, 300));
  }
}
