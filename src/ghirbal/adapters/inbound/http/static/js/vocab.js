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

// ---- Arabic count grammar (F030) ------------------------------------------------------------------
// Arabic inflects a counted noun by its count: 1 singular, 2 dual, 3–10 plural, 11+ singular-accusative
// (tamyiz), 100s singular — so "3 سيرة", "2 معايير", "1 معايير" all read as machine-translation to a
// Gulf recruiter. Intl.PluralRules("ar") is built into every supported browser AND node (zero-dep) and
// returns the CLDR category (one|two|few|many|other|zero); we map it to the right noun form. A form
// containing "#" gets the numeral substituted (3 سِيَر, 11 سيرة); the one/two forms omit "#" because the
// Arabic word itself already carries the count (سيرة واحدة / سيرتان), so no numeral is prepended. Add a
// noun by adding a forms table — never by branching in code. (Dual case-ending إعراب — سيرتان vs سيرتين —
// is not modelled; the nominative dual is used throughout, a deliberate, documented UI simplification.)
const _AR_PLURAL = new Intl.PluralRules("ar");

export function countAr(n, forms) {
  const form = forms[_AR_PLURAL.select(n)] ?? forms.other;
  return form.replace("#", n);
}

const CV_FORMS = { zero: "# سِيَر", one: "سيرة واحدة", two: "سيرتان", few: "# سِيَر", many: "# سيرة", other: "# سيرة" };
const CV_SELECTED_FORMS = {
  zero: "# سِيَر مختارة",
  one: "سيرة واحدة مختارة",
  two: "سيرتان مختارتان",
  few: "# سِيَر مختارة",
  many: "# سيرة مختارة",
  other: "# سيرة مختارة",
};
const FILE_FORMS = { zero: "# ملفات", one: "ملف واحد", two: "ملفان", few: "# ملفات", many: "# ملفًا", other: "# ملف" };
const CRITERIA_FORMS = { zero: "# معايير", one: "معيار واحد", two: "معياران", few: "# معايير", many: "# معيارًا", other: "# معيار" };
const CANDIDATE_FORMS = { zero: "# مرشّح", one: "مرشّح واحد", two: "مرشّحان", few: "# مرشّحين", many: "# مرشّحًا", other: "# مرشّح" };

export const cvCount = (n) => countAr(n, CV_FORMS); // "سيرة واحدة" / "سيرتان" / "3 سِيَر" / "11 سيرة"
export const cvsSelected = (n) => countAr(n, CV_SELECTED_FORMS); // + the agreeing "مختارة/مختارتان"
export const fileCount = (n) => countAr(n, FILE_FORMS); // "ملف" (the upload cap counts raw files)
export const criteriaCount = (n) => countAr(n, CRITERIA_FORMS); // "معيار واحد" / "معياران" / "3 معايير"
export const candidateCount = (n) => countAr(n, CANDIDATE_FORMS); // "مرشّح واحد" / "3 مرشّحين" / "11 مرشّحًا"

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
  return "اكتمل التحليل: " + candidateCount(count) + " — القائمة كاملة، القرار لك.";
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
    cvCount(unscored) +
    ". تحقّق من تشغيل النموذج ثم أعِد المحاولة."
  );
}

// ---- consolidated UI copy (F017/F081) -------------------------------------------------------------
// R-I18N-1 mandates ONE localization home; these were inline Arabic literals scattered across main.js,
// wizard_view.js, results.js, batch.js, evidence.js, export.js, upload.js. Moved here verbatim so a
// future English UI is a data addition (ADR-0011), not a shotgun edit. Non-user-visible tokens (event
// names, CSS classes, DOM ids, dataset keys) deliberately stay in their modules. index.html's static
// markup keeps its copy — the one place a translator expects the template.

// Stepper dot labels (the `key`s that pair with them are reducer screen keys, so they stay in the view).
export const STEP_LABELS = { upload: "السِّيَر", jd: "الوصف", criteria: "المعايير", run: "التحليل" };

// Screen 1 — upload.
export const NO_FILES_YET = "لم تُختَر ملفات بعد.";
// The per-batch cap message (F024): names the actual count and the cap, both grammatically inflected.
export function batchCapMessage(count, max) {
  return "اخترت " + fileCount(count) + "؛ الحد الأقصى " + cvCount(max) + " في الدفعة الواحدة — اختر " + cvCount(max) + " أو أقل.";
}

// Screen 2 — job description.
export const JD_NOT_JD_WARNING =
  "اكتشف الذكاء الاصطناعي أنّ النصّ لا يبدو وصفًا وظيفيًّا (قد يكون سيرة). قد تكون النتائج غير دقيقة. أتريد المتابعة؟";
export const JD_CONTINUE_ANYWAY_LABEL = "متابعة رغم ذلك ←";
export const JD_NEXT_LABEL = "التالي: المعايير ←";
export const SUGGESTING_HINT = "…يقرأ الوصف ويقترح المعايير";
export const DRAFT_MAYBE_TRUNCATED = "مسوّدة مقترَحة — قد تكون ناقصة، أكمِلها وعدّلها؛ القرار لك.";

// Screen 3 — criteria (edit + review).
export const CRITERIA_SUGGESTED_HINT = "هذه مسوّدة مقترَحة من الوصف — راجِعها وعدّلها بحرّية؛ القرار لك.";
export const ASSEMBLING_HINT = "…جاري تحضير المعايير";
export const NEED_ONE_CRITERION = "أضِف متطلبًا واحدًا على الأقل.";
export const ASSEMBLE_FAILED = "تعذّر تحضير المعايير.";
export const WRONG_BOX_WARNING =
  "ما كتبتَه يبدو مستندًا كاملًا (سيرة أو وصف)، لا قائمة معايير. عدّله — أو اضغط «راجِع» مجدّدًا لاستخدامه كما هو.";
export const CRITERIA_REVIEW_HEAD = "راجِع المعايير قبل الاعتماد — القرار لك:";
export const CONFIRM_TRUST = "لن يُرفض أحد تلقائيًا — القرار النهائي لك.";
export const EDIT_CRITERIA_LABEL = "→ عدّل المعايير";
export const APPROVE_CRITERIA_LABEL = "اعتمد المعايير ←";
export const APPROVE_FAILED = "تعذّر الاعتماد.";
export const MUST_BADGE = "إلزامي"; // per-criterion mandatory badge (same word as the CATEGORY_GROUPS title)
// The review meta line: criteria count · CV count · the pending version's short hash.
export function criteriaReviewMeta(nReqs, nCvs, version) {
  return criteriaCount(nReqs) + " · " + cvCount(nCvs) + " · النسخة " + (version || "").slice(0, 8);
}

// Screen 4 — run (quick test + start).
export function runIntroGated(nCvs) {
  return "لديك " + cvCount(nCvs) + ". جرّب سيرةً واحدة أوّلًا لترى نتيجةً حقيقيّة قبل تحليل الكل.";
}
export function runIntroReady(nCvs) {
  return "جاهز لتحليل " + cvCount(nCvs) + ".";
}
export const TESTING_ONE_HINT = "…يحلّل سيرة واحدة";
export const TEST_FAILED = "تعذّر الاختبار.";
export const PREVIEW_PREFIX = "معاينة: ";
export const PREVIEW_COVERAGE = " — التغطية ";
export const MUST_GAP_LABEL = "نقص إلزامي"; // short flag form (BAND_AR carries the long "نقص في متطلب إلزامي")
export const NEEDS_REVIEW_LABEL = "بحاجة مراجعة";
export const PREVIEW_TIP = "معاينة لسيرة واحدة — إن بدت خاطئة فارجع وعدّل المعايير، ثم ابدأ تحليل الكل.";

// Wizard-step network failure (a stopped local server): recovery guidance, not a stuck "…reading" hint.
export const SERVER_ERR = "تعذّر الاتصال بالخادم المحلّي — حاوِل مجدّدًا.";

// Roster + batch run (results.js / batch.js).
export const RUN_STARTING = "يبدأ التحليل…";
export function progressText(done, total) {
  return "يقرأ السِّيَر… " + done + " من " + total;
}
export function resultsHeader(count) {
  return "النتائج (" + candidateCount(count) + ") — كل مرشّح ظاهر، القرار لك:";
}
export const EXPORT_LABEL = "تصدير القائمة كاملة (CSV)";
export const RETRY_LABEL = "أعد المحاولة";
export const BAND_EMPTY = "لا أحد في هذه الفئة";
export const PICK_AT_LEAST_ONE_CV = "اختر ملف سيرة واحدًا على الأقل.";
export const BATCH_START_FAILED = "تعذّر بدء الفرز.";
export const BATCH_COMPLETE_FAILED = "تعذّر إكمال الفرز.";
export const BATCH_POLL_FAILED = "تعذّرت متابعة الفرز.";
export const LOCAL_CONNECTION_ERROR = "خطأ في الاتصال المحلي.";

// Evidence panel (evidence.js).
export const LOADING_EVIDENCE = "يقرأ الأدلّة…";
export const EVIDENCE_FAILED = "تعذّرت قراءة الأدلّة.";

// CSV export (export.js).
export const YES = "نعم";
export const NO = "لا";
export const EXPORT_FAILED = "تعذّر التصدير.";
export function exportedNotice(count) {
  return "صُدِّرت " + count + " من " + count + " — القائمة كاملة.";
}
