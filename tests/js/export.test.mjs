// JS unit tests for the security-critical, JS-only CSV export (ADR-0018). node --test, zero deps.
import test from "node:test";
import assert from "node:assert/strict";

import {
  csvCell,
  toCsv,
} from "../../src/ghirbal/adapters/inbound/http/static/js/export.js";
import { percentText } from "../../src/ghirbal/adapters/inbound/http/static/js/vocab.js";

const scored = (over) => ({
  filename: "cv.txt",
  cv_id: "cv.txt#0",
  band: "no_gap",
  error: null,
  summary: { percent: 90, needs_review: false, must_have_gap: false },
  ...over,
});

test("csvCell: plain text is unchanged", () => {
  assert.equal(csvCell("علي"), "علي");
});

test("csvCell: null/undefined become empty", () => {
  assert.equal(csvCell(null), "");
  assert.equal(csvCell(undefined), "");
});

test("csvCell: neutralizes a leading formula/DDE char (INV-7)", () => {
  assert.equal(csvCell("=cmd|calc"), "'=cmd|calc");
  for (const c of ["+", "-", "@", "\t"]) {
    assert.ok(csvCell(c + "x").startsWith("'"), `unguarded leading ${JSON.stringify(c)}`);
  }
  // CR is BOTH a formula trigger and an RFC-4180 special: it is guarded (') then the cell is quoted.
  assert.ok(csvCell("\rx").includes("'\r"), "CR not guarded before quoting");
});

test("csvCell: RFC-4180 quotes comma/quote/newline and doubles quotes", () => {
  assert.equal(csvCell('he, "said"'), '"he, ""said"""');
  assert.equal(csvCell("a\nb"), '"a\nb"');
});

test("csvCell: guards THEN quotes a dangerous cell that also has a comma", () => {
  assert.equal(csvCell("=a,b"), "\"'=a,b\""); // leading ' added, then whole cell quoted
});

test("toCsv: exactly one row per candidate plus a header (INV-5)", () => {
  const rows = toCsv([scored(), scored({ band: "unreadable", error: "x", summary: null })]).split(
    "\r\n",
  );
  assert.equal(rows.length, 3);
});

test("toCsv: null coverage is blank, a real 0% is kept (INV-4)", () => {
  const nul = toCsv([scored({ summary: { percent: null, needs_review: true, must_have_gap: false } })]);
  const zero = toCsv([scored({ summary: { percent: 0, needs_review: false, must_have_gap: false } })]);
  assert.equal(nul.split("\r\n")[1].split(",")[3], ""); // التغطية blank, not "0%"
  assert.ok(zero.split("\r\n")[1].split(",")[3].includes("0%"));
});

test("toCsv: hostile filename is neutralized in its cell", () => {
  const row = toCsv([scored({ filename: "=cmd|calc!A1" })]).split("\r\n")[1];
  assert.ok(row.startsWith("'="));
});

test("percentText: one formatter for the roster, the card, and the export (no drift)", () => {
  assert.equal(percentText(45.5, "—"), "45.5%"); // verbatim server value — NOT rounded to "46%"
  assert.equal(percentText(0, "—"), "0%"); // a real 0% is kept, never coalesced (INV-4)
  assert.equal(percentText(null, "—"), "—"); // roster sentinel for a null/unreadable coverage
  assert.equal(percentText(undefined, ""), ""); // export sentinel — a blank CSV cell
});

test("toCsv: band maps to its Arabic label, error goes to the note column", () => {
  const cols = toCsv([scored({ band: "unreadable", error: "unsupported", summary: null })])
    .split("\r\n")[1]
    .split(",");
  assert.equal(cols[2], "غير مقروء");
  assert.equal(cols[6], "unsupported"); // an unknown token surfaces verbatim — never dropped (INV-5)
});

test("toCsv: a category error token maps to its honest Arabic note (F036)", () => {
  // The roster shows an honest per-cause chip; the CSV note must agree — a backend fault is NOT
  // "could not read the file", so the recruiter fixes the model, not a perfectly good CV.
  const cols = toCsv([scored({ band: "unreadable", error: "model_unavailable", summary: null })])
    .split("\r\n")[1]
    .split(",");
  assert.equal(cols[6], "توقّف النموذج — لم تُقيَّم");
  assert.notEqual(cols[6], "model_unavailable"); // the raw token never lands in the recruiter's CSV
});
