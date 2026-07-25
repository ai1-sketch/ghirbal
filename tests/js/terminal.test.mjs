// The batch-lifecycle mapping — the done/cancelled/model-down/internal branching that decides whether
// a terminal snapshot shows a roster or the dead-end failure screen (F013/F036, INV-5). Pure, so it
// runs under node --test with no DOM, the same way bands.test.mjs covers the pure bucketing.
import test from "node:test";
import assert from "node:assert/strict";

import { terminalIntent } from "../../src/ghirbal/adapters/inbound/http/static/js/terminal.js";

test("done -> the full roster, no banner", () => {
  const intent = terminalIntent({ status: "done", total: 4, items: [{}, {}, {}, {}] });
  assert.equal(intent.kind, "roster");
  assert.equal(intent.notice, "");
  assert.equal(intent.alert, false);
});

test("cancelled -> the PARTIAL roster + a note stating the completed fraction (F013, INV-5)", () => {
  // 3 of 10 finished before the stop; the already-scored CVs are NOT dropped — a roster, not a
  // dead-end — and the note is honest about how many of the whole selection completed.
  const intent = terminalIntent({ status: "cancelled", total: 10, items: [{}, {}, {}] });
  assert.equal(intent.kind, "roster");
  assert.equal(intent.alert, false);
  assert.ok(intent.notice.includes("3") && intent.notice.includes("10"), intent.notice);
});

test("failed + model_unavailable -> the partial roster + an ALERT naming the unscored count (F036, INV-5)", () => {
  // The model server died mid-batch, but 2 of 5 were already scored — those must still show (INV-5),
  // so this is a roster with an alert banner, NOT the failure dead-end that would drop them. The
  // banner names the 3 that were never scored (total - scored), not the file, so the recruiter
  // restarts the model instead of re-saving good CVs.
  const st = {
    status: "failed",
    failure: "model_unavailable",
    total: 5,
    items: [{ scorecard_id: "a" }, { scorecard_id: "b" }, { scorecard_id: null }, {}, {}],
  };
  const intent = terminalIntent(st);
  assert.equal(intent.kind, "roster");
  assert.equal(intent.alert, true);
  assert.ok(intent.notice.includes("3"), intent.notice);
});

test("failed + internal -> the dead-end failure screen (no trustworthy partial roster)", () => {
  const intent = terminalIntent({ status: "failed", failure: "internal", total: 4, items: [] });
  assert.equal(intent.kind, "failure");
});

test("failed with an absent/unknown cause -> the failure screen, never a silent roster", () => {
  assert.equal(terminalIntent({ status: "failed", failure: null, total: 0, items: [] }).kind, "failure");
  assert.equal(
    terminalIntent({ status: "failed", failure: "something_new", total: 0, items: [] }).kind,
    "failure",
  );
});
