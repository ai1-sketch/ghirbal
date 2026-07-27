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
    // The wrong-box override (F015/F084): a document-shaped criteria box makes assemble WARN instead of
    // advancing; this arms so the NEXT assemble forces it through (the human decides, INV-8). Scoped to
    // the edit screen — leaving it or editing the boxes disarms it. Owned here, not the controller, so
    // the whole arm/scope/clear/consume cycle is a pure, node-tested flow rule (ADR-0024).
    wrongBoxWarned: false,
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

// The two rubric-request origin signals, derived PURELY from ctx (ADR-0024/0015). force_criteria is the
// human's wrong-box override; criteria_suggested may let the server SKIP the wrong-box classify — but
// ONLY when not overriding AND the boxes are still byte-identical to the suggestion. Kept here, not in
// the controller, so the "never conflate the override with the honest-origin signal" coupling ADR-0015
// warns about is one pure, node-tested rule rather than two lines of controller arithmetic.
export function forceCriteria(ctx) {
  return ctx.wrongBoxWarned;
}
export function criteriaSuggestedSignal(ctx) {
  return !ctx.wrongBoxWarned && criteriaAreSuggested(ctx);
}

export function canStart(ctx, testGate) {
  return ctx.rubricApproved && (!showTest(ctx, testGate) || ctx.tested);
}

// Changing a score-affecting input invalidates everything downstream (INV-8, ADR-0024): a stale
// approved version must never be scored, nor may its quick-test preview survive.
function _invalidateRubric(ctx) {
  // A score-affecting edit also disarms a pending wrong-box override (any edit re-arms the classify).
  return { ...ctx, rubricVersion: null, requirements: [], rubricApproved: false, tested: false, wrongBoxWarned: false };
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
  // Changing the CV selection invalidates a prior quick-test (it scored the OLD first file), so the
  // stale preview is cleared (renderRun keys on `tested`) and the test-gate re-arms for the new set.
  filesChanged: (ctx, e) => ({ ctx: { ...ctx, nCvs: e.nCvs, tested: false } }),

  // A JD change sheds its stale suggestion and invalidates the rubric derived from the old context.
  jdChanged: (ctx, e) => ({
    ctx: _invalidateRubric({ ..._shedStaleSuggestion(ctx), jdText: e.text, jdIsNotJd: false }),
  }),

  // The upload cap is enforced HERE, keeping the real count. The controller used to zero the count on
  // over-cap, which then rendered a misleading "no files selected" message (Fable F2).
  toJd: (ctx, e) => {
    const max = e.max ?? Infinity;
    return ctx.nCvs >= 1 && ctx.nCvs <= max ? { ctx: { ...ctx, screen: "jd" } } : { ctx };
  },

  // Skip changes the score-affecting JD context to empty, so it follows the same invalidation rule.
  skipJd: (ctx) => ({
    ctx: _invalidateRubric({
      ..._shedStaleSuggestion(ctx),
      screen: "criteriaEdit",
      jdText: "",
      jdIsNotJd: false,
    }),
  }),

  // Forward from the JD screen drafts criteria from the JD — but ONLY when the boxes are empty. If
  // criteria already exist (a prior draft, edited or not, or hand-typed), navigate and PRESERVE them;
  // re-suggesting would silently overwrite the human's authored criteria (Fable F1, "القرار لك"). A JD
  // *change* sheds an unedited suggestion first, so a changed JD arrives here empty and re-drafts.
  jdNext: (ctx) => {
    if (!ctx.jdText.trim()) return { ctx }; // an empty JD can't advance here — Skip is the empty path
    return hasAtLeastOneCriterion(ctx)
      ? { ctx: { ...ctx, screen: "criteriaEdit" } }
      : { ctx, effect: "suggest" };
  },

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

  // "Continue anyway" confirms the current JD rather than changing it, so no new invalidation is due;
  // a stale suggestion is still shed, while any earlier jdChanged event already invalidated the rubric.
  jdContinueAnyway: (ctx) => ({ ctx: { ..._shedStaleSuggestion(ctx), screen: "criteriaEdit" } }),

  // Guarded to the edit screen — the textareas are hidden elsewhere so it only fires there anyway;
  // the guard keeps the reducer self-consistent if fed an off-screen change (defense in depth).
  criteriaChanged: (ctx, e) =>
    ctx.screen === "criteriaEdit"
      ? { ctx: _invalidateRubric({ ...ctx, must: e.must, nice: e.nice }) }
      : { ctx },

  criteriaNext: (ctx) => (hasAtLeastOneCriterion(ctx) ? { ctx, effect: "assemble" } : { ctx }),

  assembleResult: (ctx, e) => {
    if (ctx.screen !== "criteriaEdit") return { ctx }; // a stale assemble result is ignored
    // The box looks like a whole document, not a criteria list: stay and ARM the override so pressing
    // "review" again forces it through (the controller shows the warning note). Consumed by the next
    // assemble, disarmed by any edit/navigation (see _invalidateRubric + reduce's screen scope).
    if (e.isDocument) return { ctx: { ...ctx, wrongBoxWarned: true } };
    return {
      ctx: {
        ...ctx,
        screen: "criteriaReview",
        rubricVersion: e.version,
        requirements: e.requirements ?? [],
        wrongBoxWarned: false, // a clean assemble consumes/clears any pending override
      },
    };
  },

  editFromReview: (ctx) => ({ ctx: { ...ctx, screen: "criteriaEdit" } }),

  approve: (ctx) => (ctx.rubricVersion ? { ctx, effect: "approve" } : { ctx }),

  // Only advances from the review screen — a stale approve result after "عدّل المعايير" is ignored (U2).
  approveOk: (ctx) =>
    ctx.screen === "criteriaReview" ? { ctx: { ...ctx, screen: "run", rubricApproved: true } } : { ctx },

  // The run-screen events guard on `screen === "run"` so the reducer is provably safe in isolation
  // (ADR-0024) — it must not assume the controller only dispatches them on-screen. Without it a stale
  // `start` (rubric still approved + tested) would re-fire the whole batch, and a late `testOk` after
  // a re-arming filesChanged would unlock Start for a set that was never quick-tested.
  test: (ctx, e) =>
    ctx.screen === "run" && ctx.rubricApproved && showTest(ctx, e.testGate)
      ? { ctx, effect: "analyzeOne" }
      : { ctx },

  testOk: (ctx) => (ctx.screen === "run" ? { ctx: { ...ctx, tested: true } } : { ctx }),

  start: (ctx, e) =>
    ctx.screen === "run" && canStart(ctx, e.testGate)
      ? { ctx: { ...ctx, screen: "results" }, effect: "analyzeAll" }
      : { ctx },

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
  let c = next.ctx;
  // The wrong-box override is scoped to the edit screen: any navigation off it disarms the override,
  // just as it is consumed only by a re-assemble ON that screen. One central rule mirrors the line the
  // controller used to run on every dispatch, now pure + node-tested (F015/F084).
  if (c.screen !== "criteriaEdit" && c.wrongBoxWarned) c = { ...c, wrongBoxWarned: false };
  return { ctx: c, effect: next.effect ?? null };
}
