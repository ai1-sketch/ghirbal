// The controller's stale-response race guard, extracted as a PURE, node-testable unit (ADR-0024,
// F073/F074). A monotone generation counter: every dispatch bumps it; an in-flight effect stamps the
// value at launch and, after EACH await, asks isCurrent(stamp) — false once the world moved on (the
// user typed, navigated, or Skipped), so the late result is dropped. This is the PRIMARY defense
// against the U1/U2/U3 stale-response races; the reducer's screen-guards are the backstop.
//
// Why its own module: main.js resolves DOM refs at import, so the guard could never be unit-tested
// while it lived there as a bare `let gen`. ADR-0024 records that a real regression (a check after only
// ONE of two awaits) once slipped through precisely because this logic was invisible to the node gate.
// The decision is now pure and pinned by gen.test.mjs — bump/stamp/isCurrent with no DOM, no fetch.
export function makeGenerationGuard() {
  let gen = 0;
  return {
    bump: () => (gen += 1), // a new action supersedes any in-flight effect
    stamp: () => gen, // an effect captures this at launch...
    isCurrent: (stamp) => stamp === gen, // ...and checks it after each await; false => drop the result
  };
}
