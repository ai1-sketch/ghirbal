// The quick-test preview pairing (preview.js, F071/F072): each verdict must carry the requirement it
// judged, or the recruiter can't act on the card's own advice ("go fix the offending criterion"). Pure,
// so it is node-tested here (renderTestCard's DOM output stays a browser concern, ADR-0018 §3).
import test from "node:test";
import assert from "node:assert/strict";

import { previewRows } from "../../src/ghirbal/adapters/inbound/http/static/js/preview.js";
import { rubricById, setRubric } from "../../src/ghirbal/adapters/inbound/http/static/js/state.js";

test("each preview row pairs a verdict + its quotes with the requirement label it judged", () => {
  const card = {
    scored: [
      { requirement_id: "r1", verdict: "supported", evidence: ["خبرة 6 سنوات في البنوك"] },
      { requirement_id: "r2", verdict: "unsupported", evidence: [] },
    ],
  };
  const rows = previewRows(card, (id) => ({ r1: "خبرة ٥ سنوات", r2: "شهادة جامعية" })[id] || id);
  assert.equal(rows.length, 2);
  assert.deepEqual(rows[0], {
    label: "خبرة ٥ سنوات",
    verdict: "supported",
    quotes: ["خبرة 6 سنوات في البنوك"],
  });
  // The SECOND verdict must carry the SECOND requirement's label — not drift by one, not go anonymous.
  assert.equal(rows[1].label, "شهادة جامعية");
  assert.equal(rows[1].verdict, "unsupported");
});

test("a preview row falls back to the requirement id when the rubric map lacks a label (like evidence.js)", () => {
  // The default labelFor reads the shared rubricById; unknown ids fall back to the id, never blank.
  const before = previewRows({ scored: [{ requirement_id: "r9", verdict: "partial", evidence: [] }] });
  assert.equal(before[0].label, "r9");
  setRubric([{ id: "r9", text: "رخصة قيادة سارية" }]);
  const after = previewRows({ scored: [{ requirement_id: "r9", verdict: "partial", evidence: [] }] });
  assert.equal(after[0].label, "رخصة قيادة سارية"); // now the real label from the assembled rubric
  setRubric([]); // leave the shared map clean for any other test importing it
  assert.equal(Object.keys(rubricById).length, 0);
});
