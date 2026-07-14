// JS unit tests for the pure band bucketing + the section totality invariant (ADR-0018).
import test from "node:test";
import assert from "node:assert/strict";

import {
  byPercentDesc,
  rowsForSection,
} from "../../src/ghirbal/adapters/inbound/http/static/js/bands.js";
import {
  BAND_AR,
  SECTIONS,
} from "../../src/ghirbal/adapters/inbound/http/static/js/vocab.js";

test("byPercentDesc: coverage descending, null/missing sorts last", () => {
  const items = [
    { summary: { percent: 50 } },
    { summary: { percent: null } },
    { summary: { percent: 90 } },
    { summary: null },
  ];
  const order = [...items].sort(byPercentDesc).map((i) => (i.summary ? i.summary.percent : "none"));
  assert.deepEqual(order, [90, 50, null, "none"]);
});

test("rowsForSection: filters by band, drops no one, orders by coverage", () => {
  const items = [
    { band: "strong", summary: { percent: 10 } },
    { band: "needs_review", summary: { percent: 99 } },
    { band: "strong", summary: { percent: 80 } },
  ];
  const rows = rowsForSection(items, { bands: ["strong"] });
  assert.deepEqual(rows.map((r) => r.summary.percent), [80, 10]);
});

test("SECTIONS: every band lands in EXACTLY one section (INV-5 totality)", () => {
  for (const band of Object.keys(BAND_AR)) {
    const covering = SECTIONS.filter((s) => s.bands.includes(band));
    assert.equal(covering.length, 1, `band '${band}' is in ${covering.length} sections, must be 1`);
  }
});

test("SECTIONS: no section references an unknown band", () => {
  for (const s of SECTIONS) {
    for (const b of s.bands) assert.ok(b in BAND_AR, `section references unknown band '${b}'`);
  }
});
