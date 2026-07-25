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

// ---- wizard + batch-lifecycle strings (F013/F036/F069/F078) ---------------------------------------
// New user-facing copy lives HERE, not hardcoded in the JS/HTML, per the project's vocab rule; the
// interpolating ones are functions (like percentText above), the fixed ones are constants.

// Per-row honest labels for a CV that became a REVIEW ROW instead of a scorecard. The KEYS mirror the
// server's BatchItemError enum, carried verbatim in BatchItemOut.error (unreadable | model_unavailable
// | timeout | storage | other). A storage/timeout/model row must NOT read as "could not read the CV"
// — each cause gets its own honest label so the recruiter fixes the right thing, the file vs the model
// (F036). An unknown/absent token falls back to `other` at the call site (best-effort, like BAND_AR).
export const ERROR_AR = {
  unreadable: "تعذّرت قراءة الملف",
  model_unavailable: "توقّف النموذج — لم تُقيَّم",
  timeout: "انتهت مهلة النموذج — لم تُقيَّم",
  storage: "تعذّر حفظ النتيجة",
  other: "تعذّر التقييم",
};

export const RUNNING_TITLE = "جارٍ التحليل";
export const STOP_LABEL = "أوقِف التحليل";
export const STOPPING_LABEL = "…جارٍ الإيقاف";
export const START_OVER_LABEL = "ابدأ من جديد";

// A stale per-process CSRF token 403s after a LOCAL SERVER RESTART; no retry can ever succeed — only
// a page reload fetches a fresh token — so the guidance is "reload", never "try again" (F069).
export const SESSION_STALE_MSG =
  "انتهت صلاحية الجلسة (رُبّما أُعيد تشغيل الخادم المحلّي) — أعِد تحميل الصفحة للمتابعة.";

// The batch's total decoded size exceeds the server budget — deterministic for this selection, so the
// client can refuse it before reading a byte (F024) with the SAME message the server 413 carries.
export const BATCH_TOO_BIG_MSG =
  "حجم الملفات مجتمعةً كبير جدًا — قلّل عدد الملفات أو اختر ملفات أصغر.";

// Completion announcement for the polite live region (F038): an honest, count-stamped line.
export function completedNotice(count) {
  return "اكتمل التحليل: " + count + " مرشّح — القائمة كاملة، القرار لك.";
}

// The recruiter STOPPED the run (F013): the roster below is the CVs that finished before the stop,
// stated honestly as a fraction of the whole selection so nothing reads as hidden or complete.
export function cancelledNotice(shown, total) {
  return "أوقفتَ التحليل — النتائج أدناه للسِّيَر التي اكتملت (" + shown + " من " + total + ").";
}

// The MODEL SERVER went away mid-batch (F036): the run stopped, so some CVs were never scored. Name
// the real cause (the backend, not the files) and how many, so the recruiter restarts the model.
export function modelDownNotice(unscored) {
  return (
    "توقّف خادم النموذج أثناء التحليل — لم تُقيَّم " +
    unscored +
    " سيرة. تحقّق من تشغيل النموذج ثم أعِد المحاولة."
  );
}
