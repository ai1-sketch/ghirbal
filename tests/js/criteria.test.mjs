// The pure "did the human paste a JD into the must-have box?" nudge (ADR-0022). Never blocks.
import test from "node:test";
import assert from "node:assert/strict";

import {
  looksLikeJdPaste,
  MANY_LINES,
} from "../../src/ghirbal/adapters/inbound/http/static/js/criteria.js";

test("hand-typed atomic criteria do NOT trip the hint", () => {
  assert.equal(looksLikeJdPaste("خبرة في Python\nقيادة فريق\nإجادة الإنجليزية"), false);
  assert.equal(looksLikeJdPaste(""), false);
});

test("markdown headers and bullets look like a pasted JD", () => {
  assert.equal(looksLikeJdPaste("## المسؤوليات"), true);
  assert.equal(looksLikeJdPaste("* دمج النماذج اللغوية"), true);
  assert.equal(looksLikeJdPaste("- Docker\n- Kubernetes"), true);
  assert.equal(looksLikeJdPaste("1. أول متطلب\n2. ثاني متطلب"), true);
});

test("an unusually long list looks like a paste even with no markdown", () => {
  const many = Array.from({ length: MANY_LINES + 1 }, (_, i) => `requirement ${i}`).join("\n");
  assert.equal(looksLikeJdPaste(many), true);
  const few = Array.from({ length: MANY_LINES }, (_, i) => `requirement ${i}`).join("\n");
  assert.equal(looksLikeJdPaste(few), false); // exactly the threshold is still fine
});

test("blank lines are ignored when counting", () => {
  assert.equal(looksLikeJdPaste("خبرة في Python\n\n\nقيادة فريق"), false);
});

test("a real bullet char is caught but a hyphen inside text is not", () => {
  assert.equal(looksLikeJdPaste("خبرة 3-5 سنوات في Python"), false); // hyphen mid-line, not a bullet
  assert.equal(looksLikeJdPaste("• خبرة في Python"), true);
});
