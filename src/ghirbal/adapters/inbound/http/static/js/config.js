// Server-injected limits, single-sourced from Python via <meta> (ADR-0018 pattern). Read at CALL
// time (not at import) so a non-DOM test runner can import anything that depends on this module.

// The per-batch CV cap (MAX_BATCH_CVS). Throws loudly if the meta is missing/invalid rather than
// guessing a fallback that could silently drift from the server — same fail-loud stance as the
// band/verdict contract (ADR-0018).
export function maxBatchCvs() {
  return _intMeta("ghirbal-max-batch");
}

// Above this many uploaded CVs the wizard offers a quick single-CV test first (TEST_GATE_MIN_CVS).
export function testGate() {
  return _intMeta("ghirbal-test-gate");
}

// The aggregate per-batch DECODED-bytes cap (MAX_BATCH_DECODED_BYTES). OPTIONAL, unlike the count
// caps above: returns null when the meta is absent or not yet server-injected, so the client
// pre-check (upload.overBatchBytes, F024) simply SKIPS and the server's 413 stays the authoritative
// gate — a missing value degrades gracefully, it never breaks the page. When present it lets the UI
// refuse an over-budget selection BEFORE reading a single byte, saving a doomed read+encode+upload.
export function maxBatchBytes() {
  const el = document.querySelector('meta[name="ghirbal-max-bytes"]');
  const n = el && el.content ? parseInt(el.content, 10) : NaN;
  return Number.isInteger(n) && n > 0 ? n : null;
}

function _intMeta(name) {
  const el = document.querySelector(`meta[name="${name}"]`);
  const n = el && el.content ? parseInt(el.content, 10) : NaN;
  if (!Number.isInteger(n) || n <= 0) {
    throw new Error(`missing or invalid ${name} meta`);
  }
  return n;
}
