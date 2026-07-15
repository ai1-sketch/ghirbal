// Pure upload-preparation logic — no DOM, no FileReader, so it is unit-testable under node --test
// (ADR-0018). The DOM/FileReader glue lives in batch.js and injects readOne here.

// True when a selection exceeds the server's per-batch cap. The server enforces `len(cvs) <= max`
// (MAX_BATCH_CVS), so `count > max` is the exact boundary: max is allowed, max+1 is not. Checked
// BEFORE any file is read, so an over-cap selection never loads bytes into memory nor hits the wire.
export function overBatchCap(count, max) {
  return count > max;
}

export function batchCapMessage(count, max) {
  return "اخترت " + count + " ملفًا؛ الحد الأقصى " + max + " سيرة في الدفعة الواحدة — اختر " + max + " أو أقل.";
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
