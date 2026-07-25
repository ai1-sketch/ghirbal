// The controller's stale-response race guard (gen.js), pinned as a pure unit (F073/F074). ADR-0024
// records that a real regression — a gen-check after only ONE of an effect's two awaits — once slipped
// through because this logic lived in the DOM-bound controller, invisible to the node gate. These tests
// convert "drop the comment/line at your peril" into a failing test: the drop decision is now pure.
import test from "node:test";
import assert from "node:assert/strict";

import { makeGenerationGuard } from "../../src/ghirbal/adapters/inbound/http/static/js/gen.js";

test("a launch stamp stays current until a dispatch bumps the generation", () => {
  const g = makeGenerationGuard();
  const s = g.stamp();
  assert.equal(g.isCurrent(s), true);
  g.bump(); // a dispatch (the user typed / navigated / skipped) supersedes the in-flight effect
  assert.equal(g.isCurrent(s), false); // the world moved on -> the late result must be dropped
  assert.equal(g.isCurrent(g.stamp()), true); // a freshly-launched effect is current again
});

test("independent guards don't share state (each controller instance owns its own generation)", () => {
  const a = makeGenerationGuard();
  const b = makeGenerationGuard();
  const sa = a.stamp();
  b.bump();
  assert.equal(a.isCurrent(sa), true); // bumping b must not invalidate a's in-flight effect
});

// Reproduce the controller effect shape: stamp at launch, then a gen-check after EACH await, dropping
// the result the instant the world moved on. `bumpBefore` models a navigate/skip that lands before the
// first await (U2/U3); `bumpBetween` models a same-screen edit DURING resp.json() (U1 — the exact race
// the ADR says escaped once because only the post-fetch await was guarded).
async function runEffect(guard, { bumpBefore = 0, bumpBetween = 0 } = {}) {
  const started = guard.stamp();
  for (let i = 0; i < bumpBefore; i++) guard.bump();
  await Promise.resolve(); // ~ the fetch() await
  if (!guard.isCurrent(started)) return "dropped-after-fetch";
  for (let i = 0; i < bumpBetween; i++) guard.bump();
  await Promise.resolve(); // ~ the resp.json() await
  if (!guard.isCurrent(started)) return "dropped-after-json";
  return "applied";
}

test("U1: a same-screen edit DURING resp.json() drops the late result (the SECOND await is guarded too)", async () => {
  const g = makeGenerationGuard();
  assert.equal(await runEffect(g, { bumpBetween: 1 }), "dropped-after-json");
});

test("U2/U3: a navigate/skip before the first await already drops the result", async () => {
  const g = makeGenerationGuard();
  assert.equal(await runEffect(g, { bumpBefore: 1 }), "dropped-after-fetch");
});

test("a result that races nothing applies (the guard never drops a current effect)", async () => {
  const g = makeGenerationGuard();
  assert.equal(await runEffect(g, {}), "applied");
});
