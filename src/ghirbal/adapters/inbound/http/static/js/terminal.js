// Pure batch-lifecycle mapping — no DOM, so the done/cancelled/model-down/internal branching
// (F013/F036) is unit-testable under node --test, the same reason bands.js was split out of the
// roster render. A TERMINAL poll snapshot becomes a render INTENT; batch.js's renderTerminal only
// turns that intent into DOM.
//
// "done" and "cancelled" both carry the partial-or-full scored roster (the server keeps every
// already-scored CV, INV-5), so both are a "roster" intent — cancelled with a note stating how many
// completed. A model-down "failed" ALSO kept its partial items, so it is a roster PLUS an aggregate
// alert banner naming the real cause and how many were never scored — it must NOT dead-end, or the
// already-scored candidates would vanish (INV-5). Only an INTERNAL/unknown failure (no trustworthy
// items) is a "failure" intent → the dead-end screen. `st.status` values are JobStatus wire strings
// and `st.failure` is a JobFailure wire string (both pinned by the JS-contract test).

import { cancelledNotice, modelDownNotice } from "./vocab.js";

export function terminalIntent(st) {
  if (st.status === "done") {
    return { kind: "roster", notice: "", alert: false };
  }
  if (st.status === "cancelled") {
    return { kind: "roster", notice: cancelledNotice(st.items.length, st.total), alert: false };
  }
  if (st.status === "failed" && st.failure === "model_unavailable") {
    const scored = st.items.filter((it) => it.scorecard_id).length;
    return { kind: "roster", notice: modelDownNotice(st.total - scored), alert: true };
  }
  return { kind: "failure" }; // internal/unknown failure — no trustworthy partial roster
}
