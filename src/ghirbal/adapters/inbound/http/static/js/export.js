// Full-roster CSV export (client-side, offline — INV-1). csvCell/toCsv are pure (no DOM) so they are
// unit-tested under node --test (Fix C); only exportCsv touches the DOM to trigger the download.

import { BAND_AR, CSV_HEADERS, ERROR_AR, percentText } from "./vocab.js";

// One cell: neutralize a spreadsheet formula/DDE first (a filename is attacker-influenced, INV-7),
// THEN apply RFC-4180 quoting. Order matters — guarding after quoting would hide the leading char.
export function csvCell(value) {
  let s = value === null || value === undefined ? "" : String(value);
  if (/^[=+\-@\t\r]/.test(s)) s = "'" + s;
  if (/[",\n\r]/.test(s)) s = '"' + s.replace(/"/g, '""') + '"';
  return s;
}

export function toCsv(items) {
  const lines = [CSV_HEADERS.map(csvCell).join(",")];
  for (const it of items) {
    const s = it.summary;
    const pct = percentText(s ? s.percent : null, ""); // blank for a null/unreadable coverage (INV-4)
    lines.push(
      [
        it.filename,
        it.cv_id,
        BAND_AR[it.band] || it.band,
        pct, // blank for a null/unreadable coverage — never 0 (INV-4)
        s ? (s.needs_review ? "نعم" : "لا") : "",
        s ? (s.must_have_gap ? "نعم" : "لا") : "",
        // Honest per-cause note (F036): map the server's error category to its Arabic label, matching
        // the roster chip — a storage/model row must not read as "unreadable". Unknown token falls
        // back verbatim so a cause is never dropped from the export (INV-5).
        ERROR_AR[it.error] || it.error || "",
      ]
        .map(csvCell)
        .join(","),
    );
  }
  // Exactly one row per candidate — the export can never trim the roster (INV-5).
  if (lines.length - 1 !== items.length) throw new Error("export row count mismatch");
  return lines.join("\r\n");
}

export function exportCsv(items, status) {
  let csv;
  try {
    csv = toCsv(items);
  } catch {
    status.textContent = "تعذّر التصدير.";
    return;
  }
  // A UTF-8 BOM so Excel renders the Arabic correctly; a Blob, never a network call (INV-1).
  const blob = new Blob(["\uFEFF" + csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "ghirbal-results.csv";
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  status.textContent = "صُدِّرت " + items.length + " من " + items.length + " — القائمة كاملة.";
}
