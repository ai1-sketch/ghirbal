// Unit tests for the pure wizard reducer + predicates (ADR-0024). DOM-free, so node-tested here — this
// is where the flow rules and the invalidation-on-edit are pinned (ADR-0018 §3).
import test from "node:test";
import assert from "node:assert/strict";

import {
  initialContext,
  reduce,
  hasAtLeastOneCriterion,
  criteriaAreSuggested,
  criteriaSuggestedSignal,
  forceCriteria,
  showTest,
  canStart,
} from "../../src/ghirbal/adapters/inbound/http/static/js/wizard.js";

const GATE = 5;
const ev = (type, extra = {}) => ({ type, ...extra });
// Apply a sequence of events, returning the final context.
function run(ctx, events) {
  return events.reduce((c, e) => reduce(c, e).ctx, ctx);
}

test("initial context starts on upload with nothing set", () => {
  const c = initialContext();
  assert.equal(c.screen, "upload");
  assert.equal(c.rubricApproved, false);
  assert.equal(hasAtLeastOneCriterion(c), false);
});

test("upload -> jd needs at least one CV", () => {
  const c0 = initialContext();
  assert.equal(reduce(c0, ev("toJd")).ctx.screen, "upload"); // no files yet
  const c1 = run(c0, [ev("filesChanged", { nCvs: 3 }), ev("toJd")]);
  assert.equal(c1.screen, "jd");
});

test("jdNext drafts ONLY when criteria are empty, else navigates and preserves edits (Fable F1)", () => {
  const c = { ...initialContext(), screen: "jd" };
  assert.equal(reduce(c, ev("jdNext")).effect, null); // empty JD: no call
  const withText = reduce(c, ev("jdChanged", { text: "we seek a dev" })).ctx;
  assert.equal(reduce(withText, ev("jdNext")).effect, "suggest"); // empty criteria => draft

  // A suggestion was made, the human edited it, then went Back to the JD. Forward again must NOT
  // re-suggest (that silently overwrote their edits) — navigate to criteria, preserving the edit.
  const edited = { ...withText, suggested: { must: "AI draft", nice: "" }, must: "my own edit", nice: "" };
  const r = reduce(edited, ev("jdNext"));
  assert.equal(r.effect, null); // no re-suggest
  assert.equal(r.ctx.screen, "criteriaEdit");
  assert.equal(r.ctx.must, "my own edit"); // edit preserved
});

test("the >max upload cap blocks advance but KEEPS the real count (Fable F2)", () => {
  const over = { ...initialContext(), nCvs: 501 };
  assert.equal(reduce(over, ev("toJd", { max: 500 })).ctx.screen, "upload"); // blocked
  assert.equal(reduce(over, ev("toJd", { max: 500 })).ctx.nCvs, 501); // count NOT zeroed — the message needs it
  assert.equal(reduce({ ...initialContext(), nCvs: 500 }, ev("toJd", { max: 500 })).ctx.screen, "jd"); // at cap: ok
  assert.equal(reduce({ ...initialContext(), nCvs: 0 }, ev("toJd", { max: 500 })).ctx.screen, "upload"); // none: no
});

test("criteriaChanged is a no-op off the edit screen (guard)", () => {
  const onReview = { ...initialContext(), screen: "criteriaReview", rubricVersion: "v1", rubricApproved: true };
  const r = reduce(onReview, ev("criteriaChanged", { must: "x", nice: "" })).ctx;
  assert.equal(r.rubricVersion, "v1"); // not invalidated off-screen
  assert.equal(r.must, ""); // and the change was ignored
});

test("a not-a-JD verdict stays on the JD screen with a warning flag (non-blocking)", () => {
  const c = { ...initialContext(), screen: "jd", jdText: "a cv" };
  const r = reduce(c, ev("suggestResult", { notJd: true }));
  assert.equal(r.ctx.screen, "jd");
  assert.equal(r.ctx.jdIsNotJd, true);
});

test("a JD suggestion prefills the criteria and records the snapshot", () => {
  const c = { ...initialContext(), screen: "jd", jdText: "jd" };
  const r = reduce(c, ev("suggestResult", { notJd: false, must: "A\nB", nice: "C" })).ctx;
  assert.equal(r.screen, "criteriaEdit");
  assert.deepEqual(r.suggested, { must: "A\nB", nice: "C" });
  assert.equal(r.must, "A\nB");
  assert.equal(criteriaAreSuggested(r), true); // untouched suggestion
});

test("editing a suggested criterion flips it to 'typed' (snapshot compare, not an event bit)", () => {
  const suggested = { must: "A", nice: "" };
  const base = { ...initialContext(), screen: "criteriaEdit", suggested, must: "A", nice: "" };
  assert.equal(criteriaAreSuggested(base), true);
  const edited = reduce(base, ev("criteriaChanged", { must: "A extra", nice: "" })).ctx;
  assert.equal(criteriaAreSuggested(edited), false); // any change => typed => classify
});

test("hand-typed criteria with no suggestion are 'typed'", () => {
  const c = { ...initialContext(), must: "خبرة", nice: "" };
  assert.equal(criteriaAreSuggested(c), false);
});

test("skipping the JD makes criteria mandatory by construction (empty can't advance)", () => {
  const c = run(initialContext(), [ev("filesChanged", { nCvs: 2 }), ev("toJd"), ev("skipJd")]);
  assert.equal(c.screen, "criteriaEdit");
  assert.equal(hasAtLeastOneCriterion(c), false); // nothing prefilled
  assert.equal(reduce(c, ev("criteriaNext")).effect, null); // guard blocks advance until authored
  const typed = reduce(c, ev("criteriaChanged", { must: "خبرة", nice: "" })).ctx;
  assert.equal(reduce(typed, ev("criteriaNext")).effect, "assemble"); // now it can proceed
});

test("skipJd empties the assembly context and invalidates downstream state", () => {
  const withJd = reduce({ ...initialContext(), screen: "jd" }, ev("jdChanged", { text: "JD A" })).ctx;
  const stale = {
    ...withJd,
    must: "human must",
    nice: "human nice",
    rubricVersion: "from-jd-a",
    requirements: [{ id: "r1" }],
    rubricApproved: true,
    tested: true,
  };
  const skipped = reduce(stale, ev("skipJd")).ctx;
  assert.equal(skipped.screen, "criteriaEdit");
  assert.equal(skipped.jdText, ""); // this exact value is sent as the assembly jd_context
  assert.equal(skipped.jdIsNotJd, false);
  assert.equal(skipped.rubricVersion, null);
  assert.deepEqual(skipped.requirements, []);
  assert.equal(skipped.rubricApproved, false);
  assert.equal(skipped.tested, false);
  assert.equal(skipped.must, "human must");
  assert.equal(skipped.nice, "human nice");
});

test("assemble routes to review, or stays on a wrong-box document", () => {
  const c = { ...initialContext(), screen: "criteriaEdit", must: "x" };
  assert.equal(reduce(c, ev("assembleResult", { isDocument: true })).ctx.screen, "criteriaEdit");
  const ok = reduce(c, ev("assembleResult", { isDocument: false, version: "v1" })).ctx;
  assert.equal(ok.screen, "criteriaReview");
  assert.equal(ok.rubricVersion, "v1");
});

test("approval is the one INV-8 gate and moves to run", () => {
  const c = { ...initialContext(), screen: "criteriaReview", rubricVersion: "v1" };
  assert.equal(reduce(c, ev("approve")).effect, "approve");
  const approved = reduce(c, ev("approveOk")).ctx;
  assert.equal(approved.screen, "run");
  assert.equal(approved.rubricApproved, true);
});

test("changing the CV selection invalidates a prior quick-test (stale preview + re-arm the gate)", () => {
  // A quick-test scored the OLD first CV; swapping the selection makes that preview stale and must
  // re-arm the test gate, or a preview of a CV no longer in the batch lingers (red-team RESIDUAL).
  const tested = { ...initialContext(), nCvs: 6, tested: true };
  const swapped = reduce(tested, ev("filesChanged", { nCvs: 6 })).ctx;
  assert.equal(swapped.tested, false);
});

test("editing after approval invalidates version, approval, and any test", () => {
  const c = {
    ...initialContext(),
    screen: "criteriaEdit",
    rubricVersion: "v1",
    rubricApproved: true,
    tested: true,
  };
  const edited = reduce(c, ev("criteriaChanged", { must: "new", nice: "" })).ctx;
  assert.equal(edited.rubricVersion, null);
  assert.equal(edited.rubricApproved, false);
  assert.equal(edited.tested, false);
});

test("changing the JD after approval and quick-test invalidates all derived state", () => {
  const editing = {
    ...initialContext(),
    screen: "criteriaEdit",
    jdText: "JD A",
    must: "human must",
    nice: "human nice",
  };
  const assembled = reduce(
    editing,
    ev("assembleResult", { version: "from-jd-a", requirements: [{ id: "r1" }] }),
  ).ctx;
  const approved = reduce(assembled, ev("approveOk")).ctx;
  assert.equal(approved.rubricApproved, true);
  const tested = reduce(approved, ev("testOk")).ctx;
  const backAtJd = run(tested, [ev("back"), ev("back"), ev("back")]);
  assert.equal(backAtJd.screen, "jd");

  const changed = reduce(backAtJd, ev("jdChanged", { text: "JD B" })).ctx;
  assert.equal(changed.jdText, "JD B");
  assert.equal(changed.rubricVersion, null);
  assert.deepEqual(changed.requirements, []);
  assert.equal(changed.rubricApproved, false);
  assert.equal(changed.tested, false);
  assert.equal(changed.must, "human must");
  assert.equal(changed.nice, "human nice");
});

test("showTest flips at exactly > gate; canStart needs approval + (<=gate or tested)", () => {
  const approved = { ...initialContext(), rubricApproved: true };
  assert.equal(showTest({ ...approved, nCvs: GATE }, GATE), false);
  assert.equal(showTest({ ...approved, nCvs: GATE + 1 }, GATE), true);
  // <= gate: can start with no test
  assert.equal(canStart({ ...approved, nCvs: GATE }, GATE), true);
  // > gate: must test first
  assert.equal(canStart({ ...approved, nCvs: GATE + 1, tested: false }, GATE), false);
  assert.equal(canStart({ ...approved, nCvs: GATE + 1, tested: true }, GATE), true);
  // never before approval
  assert.equal(canStart({ ...initialContext(), nCvs: 2 }, GATE), false);
});

test("test emits analyzeOne only above the gate and after approval; testOk marks it done", () => {
  const below = { ...initialContext(), screen: "run", rubricApproved: true, nCvs: 3 };
  assert.equal(reduce(below, ev("test", { testGate: GATE })).effect, null);
  const above = { ...below, nCvs: 9 };
  assert.equal(reduce(above, ev("test", { testGate: GATE })).effect, "analyzeOne");
  const done = reduce(above, ev("testOk")).ctx;
  assert.equal(done.tested, true);
});

test("start emits analyzeAll and goes to results only when canStart", () => {
  const notReady = { ...initialContext(), screen: "run", rubricApproved: true, nCvs: 9, tested: false };
  assert.equal(reduce(notReady, ev("start", { testGate: GATE })).effect, null);
  const ready = { ...notReady, tested: true };
  const r = reduce(ready, ev("start", { testGate: GATE }));
  assert.equal(r.effect, "analyzeAll");
  assert.equal(r.ctx.screen, "results");
});

test("back is pure navigation and never loses data", () => {
  const c = {
    ...initialContext(),
    screen: "criteriaReview",
    must: "keep me",
    jdText: "keep jd",
    rubricVersion: "v1",
  };
  const b = reduce(c, ev("back")).ctx;
  assert.equal(b.screen, "criteriaEdit");
  assert.equal(b.must, "keep me"); // data preserved
  assert.equal(reduce({ ...initialContext(), screen: "run" }, ev("back")).ctx.screen, "criteriaReview");
  assert.equal(reduce({ ...initialContext(), screen: "upload" }, ev("back")).ctx.screen, "upload"); // no-op
});

// ---- red-team: stale async results must not act off their screen (U1/U2 backstop) ----------------

test("a suggestResult that lands after the user left the JD screen is ignored", () => {
  // The human hit Skip/Back while /suggest was in flight; the late result must not yank them forward.
  const onCriteria = { ...initialContext(), screen: "criteriaEdit", must: "typed" };
  const r = reduce(onCriteria, ev("suggestResult", { notJd: false, must: "X", nice: "Y" }));
  assert.equal(r.ctx.screen, "criteriaEdit");
  assert.equal(r.ctx.must, "typed"); // not overwritten by the stale draft
  assert.equal(r.ctx.suggested, null);
});

test("an assembleResult that lands after the user left the edit screen is ignored", () => {
  const onReview = { ...initialContext(), screen: "criteriaReview", rubricVersion: "v-old" };
  const r = reduce(onReview, ev("assembleResult", { isDocument: false, version: "v-stale" }));
  assert.equal(r.ctx.screen, "criteriaReview");
  assert.equal(r.ctx.rubricVersion, "v-old"); // the stale assemble did not overwrite it
});

test("an approveOk that lands after the human went back to edit is ignored (no silent approval)", () => {
  const onEdit = { ...initialContext(), screen: "criteriaEdit", rubricVersion: "v1" };
  const r = reduce(onEdit, ev("approveOk"));
  assert.equal(r.ctx.screen, "criteriaEdit");
  assert.equal(r.ctx.rubricApproved, false); // INV-8: approval never happens off the review screen
});

// ---- red-team U3: abandoning/changing the JD sheds its now-stale suggested criteria ----------------

test("changing the JD sheds an untouched suggestion but keeps the human's own typed criteria", () => {
  const suggested = { must: "من الوصف", nice: "" };
  const fromJd = { ...initialContext(), screen: "criteriaEdit", suggested, must: "من الوصف", nice: "" };
  const changed = reduce(fromJd, ev("jdChanged", { text: "وصف مختلف" })).ctx;
  assert.equal(changed.must, ""); // the stale suggestion is dropped
  assert.equal(changed.suggested, null);

  const typed = { ...initialContext(), screen: "criteriaEdit", suggested: null, must: "كتبتُها بنفسي" };
  const kept = reduce(typed, ev("jdChanged", { text: "وصف" })).ctx;
  assert.equal(kept.must, "كتبتُها بنفسي"); // a human's own criteria survive a JD change
});

test("JD invalidation sheds untouched suggestions but preserves human edits to a draft", () => {
  const suggested = { must: "draft must", nice: "draft nice" };
  const untouched = { ...initialContext(), screen: "jd", jdText: "JD A", suggested, ...suggested };
  const changed = reduce(untouched, ev("jdChanged", { text: "JD B" })).ctx;
  assert.equal(changed.suggested, null);
  assert.equal(changed.must, "");
  assert.equal(changed.nice, "");

  const humanEdited = {
    ...untouched,
    must: "human edit",
    nice: "human preferred",
    rubricVersion: "stale",
    rubricApproved: true,
    tested: true,
  };
  const skipped = reduce(humanEdited, ev("skipJd")).ctx;
  assert.equal(skipped.suggested, null);
  assert.equal(skipped.must, "human edit");
  assert.equal(skipped.nice, "human preferred");
  assert.equal(skipped.rubricApproved, false);
  assert.equal(skipped.tested, false);
});

test("continuing past a not-a-JD warning sheds a prior JD's stale suggested criteria", () => {
  const suggested = { must: "قديمة", nice: "" };
  const c = { ...initialContext(), screen: "jd", jdIsNotJd: true, suggested, must: "قديمة", nice: "" };
  const r = reduce(c, ev("jdContinueAnyway")).ctx;
  assert.equal(r.screen, "criteriaEdit");
  assert.equal(r.must, ""); // the earlier suggestion no longer reflects this box
  assert.equal(r.suggested, null);
});

test("restart returns a fresh context", () => {
  const c = { ...initialContext(), screen: "results", must: "x", nCvs: 9 };
  assert.deepEqual(reduce(c, ev("restart")).ctx, initialContext());
});

test("an unknown event is a no-op", () => {
  const c = initialContext();
  assert.deepEqual(reduce(c, ev("nope")).ctx, c);
});

// ---- F015/F084: the wrong-box override is a reducer flow rule (arm / scope / clear / consume) -------

test("the override starts disarmed", () => {
  assert.equal(initialContext().wrongBoxWarned, false);
});

test("a wrong-box (document) assemble result ARMS the override without leaving the edit screen", () => {
  const c = { ...initialContext(), screen: "criteriaEdit", must: "a whole CV pasted into the box" };
  const r = reduce(c, ev("assembleResult", { isDocument: true })).ctx;
  assert.equal(r.screen, "criteriaEdit"); // stays put to show the warning
  assert.equal(r.wrongBoxWarned, true); // armed: pressing «review» again now forces it through (INV-8)
});

test("the armed override forces assembly AND drops the criteria_suggested claim (never conflated, ADR-0015)", () => {
  const suggested = { must: "A", nice: "" };
  const base = { ...initialContext(), screen: "criteriaEdit", suggested, must: "A", nice: "" };
  assert.equal(criteriaSuggestedSignal(base), true); // untouched suggestion => server may skip classify
  assert.equal(forceCriteria(base), false);
  const armed = reduce(base, ev("assembleResult", { isDocument: true })).ctx;
  assert.equal(forceCriteria(armed), true); // the human override
  assert.equal(criteriaSuggestedSignal(armed), false); // must NOT also claim "suggested" while forcing
});

test("editing the criteria CLEARS a pending override (any edit re-arms the classify)", () => {
  const armed = { ...initialContext(), screen: "criteriaEdit", wrongBoxWarned: true, must: "x" };
  const edited = reduce(armed, ev("criteriaChanged", { must: "x y", nice: "" })).ctx;
  assert.equal(edited.wrongBoxWarned, false);
});

test("leaving the edit screen disarms the override — it is scoped to that screen", () => {
  const armed = { ...initialContext(), screen: "criteriaEdit", wrongBoxWarned: true, must: "x" };
  assert.equal(reduce(armed, ev("back")).ctx.wrongBoxWarned, false); // navigation to jd disarms it
});

test("a clean assemble CONSUMES the override and advances to review", () => {
  const armed = { ...initialContext(), screen: "criteriaEdit", wrongBoxWarned: true, must: "x" };
  const r = reduce(
    armed,
    ev("assembleResult", { isDocument: false, version: "v2", requirements: [{ id: "r1" }] }),
  ).ctx;
  assert.equal(r.screen, "criteriaReview");
  assert.equal(r.wrongBoxWarned, false); // cleared on a successful assemble
});

test("a stale wrong-box result off the edit screen never arms the override", () => {
  const onReview = { ...initialContext(), screen: "criteriaReview", rubricVersion: "v1" };
  const r = reduce(onReview, ev("assembleResult", { isDocument: true })).ctx;
  assert.equal(r.wrongBoxWarned, false); // the screen guard returns before arming
  assert.equal(r.screen, "criteriaReview");
});
