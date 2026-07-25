// The honest per-cause labels + the aggregate batch notices (F013/F036/F038). Pure strings, node-only.
import test from "node:test";
import assert from "node:assert/strict";

import {
  ERROR_AR,
  cancelledNotice,
  completedNotice,
  modelDownNotice,
} from "../../src/ghirbal/adapters/inbound/http/static/js/vocab.js";

test("ERROR_AR gives each failure cause its OWN honest label — a backend fault is NOT 'unreadable CV'", () => {
  // The core of F036: a storage/timeout/model-down row must not read as "could not read the file",
  // which would send the recruiter to re-save a perfectly good CV instead of restarting the model.
  assert.notEqual(ERROR_AR.storage, ERROR_AR.unreadable);
  assert.notEqual(ERROR_AR.timeout, ERROR_AR.unreadable);
  assert.notEqual(ERROR_AR.model_unavailable, ERROR_AR.unreadable);
  for (const token of ["unreadable", "model_unavailable", "timeout", "storage", "other"]) {
    assert.equal(typeof ERROR_AR[token], "string", `missing label for '${token}'`);
    assert.ok(ERROR_AR[token].length > 0, `empty label for '${token}'`);
  }
});

test("the model-down banner names how MANY candidates were not scored (F036 aggregate)", () => {
  assert.ok(modelDownNotice(148).includes("148"));
});

test("the cancelled banner states the completed fraction honestly (F013)", () => {
  const m = cancelledNotice(50, 200);
  assert.ok(m.includes("50") && m.includes("200"));
});

test("the completion announcement carries the candidate count (F038)", () => {
  assert.ok(completedNotice(12).includes("12"));
});
