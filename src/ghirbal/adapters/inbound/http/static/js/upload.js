// Upload-preparation logic kept DOM-free (the FileReader is INJECTED, default a real one) so every
// branch is unit-testable under node --test (ADR-0018). batch.js wires these to the live DOM.

import { bytesToB64 } from "./b64.js";

// True when a selection exceeds the server's per-batch cap. The server enforces `len(cvs) <= max`
// (MAX_BATCH_CVS), so `count > max` is the exact boundary: max is allowed, max+1 is not. Checked
// BEFORE any file is read, so an over-cap selection never loads bytes into memory nor hits the wire.
export function overBatchCap(count, max) {
  return count > max;
}

// True when a selection's total DECODED bytes exceed the server's aggregate batch budget
// (MAX_BATCH_DECODED_BYTES). A File's own `.size` IS its decoded byte count and the server caps
// DECODED bytes, so summing `file.size` is the exact quantity the server's 413 checks — computable in
// microseconds before a single read (F024). Boundary matches the server's strict `>`: the cap itself
// is allowed. Best-effort UPPER bound: a file above the per-CV cap is dropped from the server's
// aggregate (it becomes a review row), which this sum can't know without that cap, so the server 413
// stays the authoritative gate — this only spares the user a doomed read+encode+upload for the
// common case (many normal-sized CVs). `maxBytes === null` (cap not injected) is handled by the caller.
export function overBatchBytes(files, maxBytes) {
  let total = 0;
  for (const file of files) total += file.size || 0;
  return total > maxBytes;
}

export function batchCapMessage(count, max) {
  return "اخترت " + count + " ملفًا؛ الحد الأقصى " + max + " سيرة في الدفعة الواحدة — اختر " + max + " أو أقل.";
}

// Read ONE file's raw bytes and base64-encode them for upload. content_b64 becomes "" on ANY failure
// — a read error (onerror) OR a throw INSIDE onload — so the promise ALWAYS settles and that one file
// becomes an honest fail-closed review row (INV-4/5), never an unsettled promise that hangs the whole
// run forever (F014). bytesToB64 can raise RangeError on a file above the JS engine's max string
// length, which the try/catch now captures instead of leaking as an uncaught error. The reader is
// injected (default: a real FileReader) so the throw path is node-testable with no DOM.
export function readOne(file, idx, makeReader = _defaultReader) {
  const base = { cv_id: file.name + "#" + idx, filename: file.name };
  return new Promise((resolve) => {
    const reader = makeReader();
    reader.onload = () => {
      try {
        resolve({ ...base, content_b64: bytesToB64(new Uint8Array(reader.result)) });
      } catch {
        resolve({ ...base, content_b64: "" }); // e.g. RangeError on a too-large file — fail closed
      }
    };
    reader.onerror = () => resolve({ ...base, content_b64: "" });
    reader.readAsArrayBuffer(file);
  });
}

function _defaultReader() {
  return new FileReader();
}

// Accept a file DROP onto the upload zone without a framework (F006): stop the browser default (which
// NAVIGATES the tab to the dropped file, destroying ALL client-held wizard state), copy the dropped
// FileList onto the real <input> so the rest of the pipeline is byte-identical to a click-select, then
// run the same filesChanged path. Pure over injected objects (event/input/onFiles) so it is
// node-testable with no DOM. Returns the number of files taken (0 = an empty/invalid drop, e.g. text).
export function acceptDrop(event, input, onFiles) {
  event.preventDefault();
  const dt = event.dataTransfer;
  const files = dt && dt.files ? dt.files : null;
  if (!files || !files.length) return 0;
  input.files = files; // a real FileList is assignable to <input type=file>.files in every modern browser
  onFiles();
  return files.length;
}

// Read files ONE AT A TIME (await each before starting the next), never all at once. This bounds
// peak memory: only a single file's raw bytes are alive during reading, instead of every selected
// file's bytes held together (which a naive Promise.all(map(read)) would do). Order is preserved so
// each row keeps its index. The assembled payload still holds one entry per CV — that is inherent to
// a single /batch request and is bounded server-side by MAX_BODY_BYTES.
export async function readFilesSequential(files, readOne) {
  const out = [];
  for (let i = 0; i < files.length; i++) {
    out.push(await readOne(files[i], i));
  }
  return out;
}
