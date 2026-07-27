// The scoring side of the wizard, split so the flow can approve, quick-test one CV, then run the whole
// batch as separate steps (ADR-0024). The poller fails closed — a gone/failed job stops it, never a
// silent forever-spin (INV-4) — and a long run is now cancellable + restartable (F013).

import { cancelBatch, getJson, postJson } from "./api.js";
import { maxBatchBytes, maxBatchCvs } from "./config.js";
import { cvsEl } from "./dom.js";
import { renderFailure, renderResults, renderRunning } from "./results.js";
import { terminalIntent } from "./terminal.js";
import { overBatchBytes, overBatchCap, readFilesSequential, readOne } from "./upload.js";
import {
  BATCH_COMPLETE_FAILED,
  BATCH_POLL_FAILED,
  BATCH_START_FAILED,
  BATCH_TOO_BIG_MSG,
  LOCAL_CONNECTION_ERROR,
  PICK_AT_LEAST_ONE_CV,
  SESSION_STALE_MSG,
  batchCapMessage,
} from "./vocab.js";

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
// a future caller can't silently lose the drop-stale protection. `onRestart` resets the controller to
// a fresh screening (no page reload) and is wired to the run screen's start-over control (F078). Since
// retry/restart/cancel make this path re-entrant, an ABANDONED run's late poll must NOT paint over the
// current roster: every write after an await is dropped once a newer action superseded us.
export async function analyzeAll(version, isCurrent, onRestart) {
  const files = cvsEl.files || [];
  const max = maxBatchCvs();
  // Pre-checks BEFORE any expensive read/encode/upload: an over-cap COUNT, or an over-budget total
  // SIZE (F024), both deterministically fail server-side — refuse here without reading a byte. A
  // deterministic failure gets no retry (re-running the same selection just re-fails); start-over only.
  if (overBatchCap(files.length, max)) {
    renderFailure(batchCapMessage(files.length, max), { retryable: false });
    return;
  }
  const maxBytes = maxBatchBytes(); // null => cap not injected => skip; server 413 stays the gate
  if (maxBytes !== null && overBatchBytes(files, maxBytes)) {
    renderFailure(BATCH_TOO_BIG_MSG, { retryable: false });
    return;
  }

  // Paint the running UI up front (immediate feedback + a place for the stop/start-over controls). The
  // job id is not known until /batch answers, so `stopRequested` bridges a stop click that lands in
  // that window — honored the moment the id arrives.
  let jobId = null;
  let stopRequested = false;
  const stop = () => {
    stopRequested = true;
    if (jobId) cancelBatch(jobId); // best-effort; the poller reaches "cancelled" and shows the partial
  };
  const setProgress = renderRunning({
    onStop: stop,
    onRestart: () => {
      stop(); // free the server's job instead of orphaning it, then reset the whole wizard
      onRestart();
    },
  });

  const cvs = await readFiles(files);
  if (!isCurrent()) return; // superseded during the file read — drop, paint nothing
  if (!cvs.length) {
    renderFailure(PICK_AT_LEAST_ONE_CV, { retryable: false });
    return;
  }
  try {
    const start = await postJson("/batch", { rubric_version: version, cvs: cvs });
    if (!isCurrent()) return;
    if (!start.ok) {
      // A stale-session 403 can NEVER succeed on retry (only a reload) — say so, offer no retry (F069).
      // A 413 (total bytes over budget) is deterministic for this selection — no retry either. Any
      // other start error may be transient, so it keeps the retry affordance.
      if (start.status === 403) {
        renderFailure(SESSION_STALE_MSG, { retryable: false });
        return;
      }
      const msg = start.status === 413 ? BATCH_TOO_BIG_MSG : BATCH_START_FAILED;
      renderFailure(msg, { retryable: start.status !== 413 });
      return;
    }
    jobId = (await start.json()).job_id;
    if (!isCurrent()) return;
    if (stopRequested) cancelBatch(jobId); // the user hit stop before the id arrived — honor it now
    const st = await pollBatch(jobId, isCurrent, setProgress);
    if (st && isCurrent()) renderTerminal(st);
  } catch {
    if (isCurrent()) renderFailure(LOCAL_CONNECTION_ERROR);
  }
}

// Render a TERMINAL poll snapshot. The honest done/cancelled/model-down/internal branching is a PURE
// mapping (terminal.js, node-tested); here we only turn its intent into DOM — a roster (with an
// optional aggregate banner) or the dead-end failure screen. INV-5: a model-down still shows its
// partial roster, only an internal/unknown failure has no trustworthy items to show.
function renderTerminal(st) {
  const intent = terminalIntent(st);
  if (intent.kind === "roster") {
    renderResults(st.items, { notice: intent.notice, alert: intent.alert });
    return;
  }
  renderFailure(BATCH_COMPLETE_FAILED); // internal/unknown failure — no trustworthy partial roster
}

// Read the selection ONE FILE AT A TIME (upload.js), so we never hold every file's bytes in memory at
// once — the memory-safety the naive Promise.all(map(read)) lacked (founder-flagged).
function readFiles(fileList) {
  return readFilesSequential(Array.from(fileList), readOne);
}

// Poll until a TERMINAL state, updating the progress line each running tick; returns the terminal
// snapshot for the caller to render, or null when the run was superseded/gone (already handled here).
async function pollBatch(jobId, isCurrent, setProgress) {
  for (;;) {
    if (!isCurrent()) return null; // an abandoned run's poll stops the moment it's superseded
    const resp = await getJson("/batch/" + jobId);
    if (!isCurrent()) return null;
    if (!resp.ok) {
      if (resp.status === 403) {
        renderFailure(SESSION_STALE_MSG, { retryable: false }); // stale token, not a retry (F069)
        return null;
      }
      renderFailure(BATCH_POLL_FAILED); // job gone — never spin, never dead-end (INV-4/5)
      return null;
    }
    const st = await resp.json();
    if (!isCurrent()) return null; // superseded during resp.json() — don't paint a stale frame
    if (st.status !== "running") return st; // terminal (done | cancelled | failed) — caller renders it
    setProgress(st.done, st.total);
    await new Promise((r) => setTimeout(r, 300));
  }
}
