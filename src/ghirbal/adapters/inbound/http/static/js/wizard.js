// The wizard's brain: a PURE, DOM-free state machine (ADR-0024). The controller (main.js) performs the
// named effects (fetches) and flips section visibility; EVERY flow rule + invalidation lives here so it
// is node-testable (ADR-0018 §3), never scattered across DOM handlers.
//
// reduce(ctx, event) -> { ctx, effect }. `effect` names a side effect the controller must run
// ("suggest" | "assemble" | "approve" | "analyzeOne" | "analyzeAll") or null. The controller feeds the
// result back as another event ("suggestResult", "assembleResult", "approveOk", "testOk"). Result-event
// handlers guard on the screen they belong to, so a stale async result that arrives after the user
// navigated is IGNORED (defense in depth; the controller's generation guard is the primary defense).

export function initialContext() {
  return {
    screen: "upload",
    nCvs: 0,
    jdText: "",
    jdIsNotJd: false, // the JD classifier flagged the JD box as a CV (non-blocking warning)
    suggested: null, // {must, nice} snapshot from the last suggest, or null — the origin baseline
    must: "",
    nice: "",
    rubricVersion: null, // the PENDING version once assembled
    requirements: [], // the assembled criteria, shown on the review screen
    rubricApproved: false, // the ONE INV-8 gate; only an approve response sets this
    tested: false,
  };
}

// ---- predicates (pure; the controller and the reducer both read these) ----------------------------

export function hasAtLeastOneCriterion(ctx) {
  return `${ctx.must}\n${ctx.nice}`.trim().length > 0;
}

// Snapshot compare (Codex, NOT an input-event dirty bit): the criteria count as "suggested" — so the
// server may skip the wrong-box classify — ONLY if a suggestion exists and BOTH boxes are still
// byte-identical to what suggest filled. Any human edit, or hand-typed text with no suggestion, reads
// as "typed" => classify. The safe default is "typed" (classify more, never less).
export function criteriaAreSuggested(ctx) {
  return ctx.suggested !== null && ctx.must === ctx.suggested.must && ctx.nice === ctx.suggested.nice;
}

export function showTest(ctx, testGate) {
  return ctx.nCvs > testGate;
}

export function canStart(ctx, testGate) {
  return ctx.rubricApproved && (!showTest(ctx, testGate) || ctx.tested);
}

// Editing criteria invalidates everything downstream (Codex): a stale approved version must never be
// scored, and a stale test must never be shown for a rubric the human just changed.
function _invalidateRubric(ctx) {
  return { ...ctx, rubricVersion: null, requirements: [], rubricApproved: false, tested: false };
}

// When the JD that produced a suggestion is changed or abandoned, drop the now-stale suggested criteria
// (red-team U3). A human's OWN typed criteria are kept — the JD is only context, not their source.
function _shedStaleSuggestion(ctx) {
  const next = { ...ctx, suggested: null };
  if (criteriaAreSuggested(ctx)) {
    next.must = ""; // only an untouched suggestion is cleared; any human edit made it "typed" => kept
    next.nice = "";
  }
  return next;
}

// ---- transitions: one small handler per event -----------------------------------------------------

const HANDLERS = {
  filesChanged: (ctx, e) => ({ ctx: { ...ctx, nCvs: e.nCvs } }),

  // A JD change invalidates a prior suggestion (it no longer reflects this JD) and its stale criteria.
  jdChanged: (ctx, e) => ({ ctx: { ..._shedStaleSuggestion(ctx), jdText: e.text, jdIsNotJd: false } }),

  toJd: (ctx) => (ctx.nCvs >= 1 ? { ctx: { ...ctx, screen: "jd" } } : { ctx }),

  skipJd: (ctx) => ({ ctx: { ..._shedStaleSuggestion(ctx), screen: "criteriaEdit" } }),

  // Leaving the JD screen forward runs the classify+draft (the classifier needs the text — so on Next,
  // never on bare entry). Stays on JD until the result arrives.
  jdNext: (ctx) => (ctx.jdText.trim() ? { ctx, effect: "suggest" } : { ctx }),

  // Only applies on the JD screen — a stale result that lands after Back/Skip is ignored (red-team U2).
  suggestResult: (ctx, e) => {
    if (ctx.screen !== "jd") return { ctx };
    if (e.notJd) return { ctx: { ...ctx, jdIsNotJd: true } }; // stay; a non-blocking "not a JD?" warning
    return {
      ctx: {
        ...ctx,
        screen: "criteriaEdit",
        jdIsNotJd: false,
        suggested: { must: e.must, nice: e.nice },
        must: e.must,
        nice: e.nice,
      },
    };
  },

  // "Continue anyway" after a not-a-JD warning: a JD "exists", but a stale suggestion is still shed.
  jdContinueAnyway: (ctx) => ({ ctx: { ..._shedStaleSuggestion(ctx), screen: "criteriaEdit" } }),

  criteriaChanged: (ctx, e) => ({ ctx: _invalidateRubric({ ...ctx, must: e.must, nice: e.nice }) }),

  criteriaNext: (ctx) => (hasAtLeastOneCriterion(ctx) ? { ctx, effect: "assemble" } : { ctx }),

  assembleResult: (ctx, e) => {
    if (ctx.screen !== "criteriaEdit") return { ctx }; // a stale assemble result is ignored
    if (e.isDocument) return { ctx }; // stay; the screen shows the wrong-box warning + an override
    return {
      ctx: { ...ctx, screen: "criteriaReview", rubricVersion: e.version, requirements: e.requirements ?? [] },
    };
  },

  editFromReview: (ctx) => ({ ctx: { ...ctx, screen: "criteriaEdit" } }),

  approve: (ctx) => (ctx.rubricVersion ? { ctx, effect: "approve" } : { ctx }),

  // Only advances from the review screen — a stale approve result after "عدّل المعايير" is ignored (U2).
  approveOk: (ctx) =>
    ctx.screen === "criteriaReview" ? { ctx: { ...ctx, screen: "run", rubricApproved: true } } : { ctx },

  test: (ctx, e) =>
    ctx.rubricApproved && showTest(ctx, e.testGate) ? { ctx, effect: "analyzeOne" } : { ctx },

  testOk: (ctx) => ({ ctx: { ...ctx, tested: true } }),

  start: (ctx, e) =>
    canStart(ctx, e.testGate) ? { ctx: { ...ctx, screen: "results" }, effect: "analyzeAll" } : { ctx },

  back: (ctx) => ({ ctx: { ...ctx, screen: _back(ctx.screen) } }),

  restart: () => ({ ctx: initialContext() }),
};

// Back is pure navigation (no data loss); criteriaReview returns to editing, run returns to review.
const _BACK = { jd: "upload", criteriaEdit: "jd", criteriaReview: "criteriaEdit", run: "criteriaReview" };

function _back(screen) {
  return _BACK[screen] ?? screen; // upload/results have no back target
}

export function reduce(ctx, event) {
  const handler = HANDLERS[event.type];
  const next = handler ? handler(ctx, event) : { ctx };
  return { ctx: next.ctx, effect: next.effect ?? null };
}
