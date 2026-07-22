// Presentation vocabulary for the results view. The band/verdict KEYS mirror the server enums
// (Band / Verdict); the Arabic labels are UI copy that MUST live here. contract.js validates these
// keys against the server-injected enum values at load, and a pytest drift test checks them in CI —
// so a rename/addition in Python that the UI forgot to mirror fails loudly, never silently (ADR-0018).

export const VERDICT_AR = {
  supported: "مؤيَّد",
  partial: "جزئي",
  unsupported: "غير مؤيَّد",
  contradicted: "متعارض",
  unassessable: "غير قابل للتقييم",
};

export const BAND_AR = {
  must_have_gap: "نقص في متطلب إلزامي",
  needs_review: "بحاجة مراجعة",
  unreadable: "غير مقروء",
  no_gap: "بلا نقص إلزاميّ",
};

// Requirement categories in display order (mandatory first). The `key`s mirror the server's
// RequirementCategory enum and are validated against the injected values at load (contract.js); the
// Arabic titles and the `must` badge flag are UI copy.
export const CATEGORY_GROUPS = [
  { key: "must_have", title: "إلزامي", must: true },
  { key: "nice_to_have", title: "مفضّل", must: false },
];

// Requirement provenance badges at the approval gate. The `key`s mirror the server's RubricSource
// enum and are validated against the injected values at load (contract.js). A criterion the MODEL
// drafted from the JD is badged so the recruiter scrutinises machine-authored text (ADR-0015); a
// human-authored ("typed") one carries NO badge — an empty label renders nothing.
export const SOURCE_AR = {
  typed: "",
  jd_extracted: "من الوصف",
};

// Three sections in human-priority order: a mandatory-requirement gap first, then anything needing a
// look (unreadable CVs live here under a distinct chip), then the clean fits. Every candidate lands
// in exactly one section — nobody is hidden (INV-5).
export const SECTIONS = [
  { title: "نقص في متطلب إلزامي", cls: "band-gap", bands: ["must_have_gap"] },
  { title: "بحاجة مراجعة", cls: "band-review", bands: ["needs_review", "unreadable"] },
  { title: "بلا نقص إلزاميّ", cls: "band-no-gap", bands: ["no_gap"] },
];

export const CSV_HEADERS = ["الملف", "المعرّف", "الفئة", "التغطية", "بحاجة مراجعة", "نقص إلزامي", "ملاحظة"];

// The ONE place a coverage percentage becomes display text: the server value verbatim (already
// rounded to 1 decimal in compute_coverage — the UI never rounds or recomputes a score, INV-2). A
// null/undefined percent is the caller's sentinel (the roster shows "—", the CSV a blank cell), never
// coalesced to 0 (INV-4). Single-sourced so the roster, the quick-test card, and the export can never
// disagree — they did: the card Math.round'd to "46%" while the roster showed the true "45.5%".
export function percentText(percent, nullText) {
  return percent === null || percent === undefined ? nullText : percent + "%";
}
