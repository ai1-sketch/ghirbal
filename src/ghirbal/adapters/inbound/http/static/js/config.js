// Server-injected limits, single-sourced from Python via <meta> (ADR-0018 pattern). Read at CALL
// time (not at import) so a non-DOM test runner can import anything that depends on this module.

// The per-batch CV cap (MAX_BATCH_CVS). Throws loudly if the meta is missing/invalid rather than
// guessing a fallback that could silently drift from the server — same fail-loud stance as the
// band/verdict contract (ADR-0018).
export function maxBatchCvs() {
  const el = document.querySelector('meta[name="ghirbal-max-batch"]');
  const n = el && el.content ? parseInt(el.content, 10) : NaN;
  if (!Number.isInteger(n) || n <= 0) {
    throw new Error("missing or invalid ghirbal-max-batch meta");
  }
  return n;
}
