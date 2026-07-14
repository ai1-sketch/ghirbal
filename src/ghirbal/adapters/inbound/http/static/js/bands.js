// Pure band bucketing — no DOM, so it is unit-testable under node --test (Fix C). The server decides
// each candidate's band (BatchItemOut.band); here we only group into a section and order the rows.

// Sort a band by coverage descending; a null/unreadable percent sorts last.
export function byPercentDesc(a, b) {
  const pa = a.summary && a.summary.percent !== null ? a.summary.percent : -1;
  const pb = b.summary && b.summary.percent !== null ? b.summary.percent : -1;
  return pb - pa;
}

// The candidates that belong in one section, ordered — filter never drops anyone (INV-5).
export function rowsForSection(items, section) {
  return items.filter((it) => section.bands.includes(it.band)).sort(byPercentDesc);
}
