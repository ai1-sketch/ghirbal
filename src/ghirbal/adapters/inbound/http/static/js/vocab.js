// Presentation vocabulary for the results view. The band/verdict KEYS mirror the server enums
// (Band / Verdict) — Fix B replaces these hardcoded keys with server-injected values + a load-time
// coverage assertion so the two can never drift silently. The Arabic labels are UI copy.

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
  strong: "مطابقة قوية",
};

// Three sections in human-priority order: a mandatory-requirement gap first, then anything needing a
// look (unreadable CVs live here under a distinct chip), then the clean fits. Every candidate lands
// in exactly one section — nobody is hidden (INV-5).
export const SECTIONS = [
  { title: "نقص في متطلب إلزامي", cls: "band-gap", bands: ["must_have_gap"] },
  { title: "بحاجة مراجعة", cls: "band-review", bands: ["needs_review", "unreadable"] },
  { title: "مطابقة قوية", cls: "band-strong", bands: ["strong"] },
];

export const CSV_HEADERS = ["الملف", "المعرّف", "الفئة", "التغطية", "بحاجة مراجعة", "نقص إلزامي", "ملاحظة"];
