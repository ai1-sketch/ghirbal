// The per-batch cap boundary and the memory-safe one-at-a-time read (ADR-0018/0019).
import test from "node:test";
import assert from "node:assert/strict";

import {
  acceptDrop,
  batchCapMessage,
  overBatchBytes,
  overBatchCap,
  readFilesSequential,
  readOne,
} from "../../src/ghirbal/adapters/inbound/http/static/js/upload.js";

test("overBatchCap: max is allowed, max+1 is not (matches server len <= max)", () => {
  assert.equal(overBatchCap(0, 500), false);
  assert.equal(overBatchCap(499, 500), false);
  assert.equal(overBatchCap(500, 500), false); // the cap itself is fine
  assert.equal(overBatchCap(501, 500), true); // one over -> refused
});

test("batchCapMessage names the actual count and the cap", () => {
  const m = batchCapMessage(600, 500);
  assert.ok(m.includes("600") && m.includes("500"));
});

test("readFilesSequential reads ONE file at a time (never concurrently)", async () => {
  let active = 0;
  let maxActive = 0;
  const order = [];
  const readOne = async (file, idx) => {
    active += 1;
    maxActive = Math.max(maxActive, active); // Promise.all(map(read)) would push this to files.length
    await new Promise((r) => setTimeout(r, 5));
    active -= 1;
    order.push(idx);
    return { cv_id: file + "#" + idx };
  };
  const out = await readFilesSequential(["a", "b", "c", "d"], readOne);
  assert.equal(maxActive, 1); // never two reads in flight -> not every file's bytes in memory at once
  assert.deepEqual(order, [0, 1, 2, 3]); // strictly sequential, order preserved
  assert.deepEqual(
    out.map((o) => o.cv_id),
    ["a#0", "b#1", "c#2", "d#3"],
  );
});

test("readFilesSequential on an empty selection is the empty array", async () => {
  assert.deepEqual(await readFilesSequential([], async () => ({})), []);
});

// ---- F024: the aggregate byte pre-check refuses a doomed batch BEFORE reading a byte -------------

test("overBatchBytes sums file sizes vs the aggregate cap (server strict >, cap itself allowed)", () => {
  const f = (size) => ({ size });
  assert.equal(overBatchBytes([f(10), f(20)], 50), false); // 30 <= 50
  assert.equal(overBatchBytes([f(30), f(20)], 50), false); // exactly 50 — the cap is allowed
  assert.equal(overBatchBytes([f(30), f(21)], 50), true); // 51 > 50 -> refuse without reading
  assert.equal(overBatchBytes([], 50), false); // empty selection
});

test("overBatchBytes treats a missing .size as 0 (defensive)", () => {
  assert.equal(overBatchBytes([{}, { size: 5 }], 10), false);
});

// ---- F014: a throw inside onload must SETTLE the promise (fail closed), never hang the whole run --

test("readOne resolves content_b64:'' when onload throws (no infinite hang on an oversized file)", async () => {
  // bytesToB64 raises RangeError('Invalid string length') on a file above the JS max string length;
  // simulate that by throwing when reader.result is read inside onload.
  const throwingReader = () => {
    const r = {
      readAsArrayBuffer() {
        this.onload();
      },
    };
    Object.defineProperty(r, "result", {
      get() {
        throw new RangeError("Invalid string length");
      },
    });
    return r;
  };
  const out = await readOne({ name: "big.pdf" }, 2, throwingReader);
  assert.equal(out.content_b64, ""); // fail-closed review row, not a permanently-unsettled promise
  assert.equal(out.cv_id, "big.pdf#2");
  assert.equal(out.filename, "big.pdf");
});

test("readOne resolves content_b64:'' on a reader error", async () => {
  const erroringReader = () => ({
    readAsArrayBuffer() {
      this.onerror();
    },
  });
  assert.equal((await readOne({ name: "x.txt" }, 0, erroringReader)).content_b64, "");
});

test("readOne base64-encodes the raw bytes on a normal read", async () => {
  const bytes = new Uint8Array([65, 66, 67]); // "ABC"
  const okReader = () => ({
    readAsArrayBuffer() {
      this.result = bytes.buffer;
      this.onload();
    },
  });
  const out = await readOne({ name: "a.txt" }, 1, okReader);
  assert.equal(out.content_b64, Buffer.from("ABC").toString("base64")); // "QUJD"
  assert.equal(out.cv_id, "a.txt#1");
});

// ---- F006: a file drop must be caught (preventDefault) and routed through the filesChanged path ---

test("acceptDrop preventDefaults, copies the files onto the input, and runs the filesChanged path", () => {
  let prevented = false;
  let notified = 0;
  const input = {};
  const files = [{ name: "a.pdf" }, { name: "b.pdf" }];
  const event = { preventDefault: () => (prevented = true), dataTransfer: { files } };
  const taken = acceptDrop(event, input, () => (notified += 1));
  assert.equal(prevented, true); // WITHOUT this the browser navigates away and destroys wizard state
  assert.equal(input.files, files); // identical to a click-select from here on
  assert.equal(notified, 1); // the same dispatch a change event triggers
  assert.equal(taken, 2);
});

test("acceptDrop still swallows a non-file/empty drop but changes nothing", () => {
  let prevented = false;
  let notified = 0;
  const input = {};
  const event = { preventDefault: () => (prevented = true), dataTransfer: { files: [] } };
  const taken = acceptDrop(event, input, () => (notified += 1));
  assert.equal(prevented, true); // a text drop must STILL be swallowed (no navigation)
  assert.equal(taken, 0);
  assert.equal(notified, 0);
  assert.equal(input.files, undefined); // input untouched
});
