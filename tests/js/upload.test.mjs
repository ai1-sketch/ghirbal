// The per-batch cap boundary and the memory-safe one-at-a-time read (ADR-0018/0019).
import test from "node:test";
import assert from "node:assert/strict";

import {
  batchCapMessage,
  overBatchCap,
  readFilesSequential,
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
