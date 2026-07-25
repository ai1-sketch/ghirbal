// The honest per-cause labels + the aggregate batch notices (F013/F036/F038). Pure strings, node-only.
import test from "node:test";
import assert from "node:assert/strict";

import {
  ERROR_AR,
  batchCapMessage,
  cancelledNotice,
  candidateCount,
  completedNotice,
  countAr,
  criteriaCount,
  cvCount,
  fileCount,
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

// ---- F030: Arabic count grammar (1 singular · 2 dual · 3–10 plural · 11+ singular-accusative) -------

test("cvCount inflects سيرة by the count (was the flat '3 سيرة' bug)", () => {
  assert.equal(cvCount(1), "سيرة واحدة"); // singular
  assert.equal(cvCount(2), "سيرتان"); // dual
  assert.equal(cvCount(3), "3 سِيَر"); // 3–10 plural
  assert.equal(cvCount(11), "11 سيرة"); // 11+ singular-accusative (tamyiz)
});

test("criteriaCount inflects معيار (was the '1 معايير' / '2 معايير' bug)", () => {
  assert.equal(criteriaCount(1), "معيار واحد");
  assert.equal(criteriaCount(2), "معياران");
  assert.equal(criteriaCount(3), "3 معايير");
  assert.equal(criteriaCount(11), "11 معيارًا");
});

test("candidateCount inflects مرشّح (the roster header / completion line)", () => {
  assert.equal(candidateCount(1), "مرشّح واحد");
  assert.equal(candidateCount(2), "مرشّحان");
  assert.equal(candidateCount(3), "3 مرشّحين");
  assert.equal(candidateCount(11), "11 مرشّحًا");
});

test("fileCount inflects ملف (the upload cap counts raw files)", () => {
  assert.equal(fileCount(1), "ملف واحد");
  assert.equal(fileCount(2), "ملفان");
  assert.equal(fileCount(3), "3 ملفات");
  assert.equal(fileCount(11), "11 ملفًا");
});

test("countAr prepends the numeral only for 3+ — the Arabic word itself carries 1 and 2", () => {
  const forms = { zero: "# صفر", one: "واحد", two: "اثنان", few: "# قليل", many: "# كثير", other: "# آخر" };
  assert.equal(countAr(1, forms), "واحد"); // no numeral: "سيرة واحدة", not "1 سيرة واحدة"
  assert.equal(countAr(2, forms), "اثنان");
  assert.equal(countAr(7, forms), "7 قليل"); // 3–10 => few, numeral shown
  assert.equal(countAr(50, forms), "50 كثير"); // 11–99 => many
  assert.equal(countAr(200, forms), "200 آخر"); // hundreds => other
});

test("batchCapMessage names and inflects BOTH counts (chosen files + the cap)", () => {
  const m = batchCapMessage(600, 500);
  assert.ok(m.includes("600") && m.includes("500")); // still names the actual numbers
  // a small cap uses the dual noun, not "2 سيرة"
  assert.ok(batchCapMessage(3, 2).includes("سيرتان"));
});
