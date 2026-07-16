// The "اقترح معايير من الوصف" assist (ADR-0022 S4): drafts criteria FROM the job description into
// the two boxes to save typing. It creates no rubric — the human then edits the boxes and approves,
// so authorship (INV-8) stays theirs. The button never overwrites boxes the human already filled.

import { postJson } from "./api.js";
import { jdEl, mustsEl, nicesEl, suggestEl, suggestNoteEl } from "./dom.js";

function note(text) {
  suggestNoteEl.hidden = false;
  suggestNoteEl.textContent = text;
}

export async function suggestCriteria() {
  const jd = jdEl.value.trim();
  if (!jd) {
    note("الصِق الوصف الوظيفي أولًا.");
    return;
  }
  // Never silently discard the human's own typed criteria for a machine draft.
  if (mustsEl.value.trim() || nicesEl.value.trim()) {
    note("الخانتان تحتويان معايير بالفعل — امسحهما إن أردت اقتراحًا جديدًا.");
    return;
  }
  suggestEl.disabled = true;
  note("...يقرأ الوصف ويقترح");
  try {
    const resp = await postJson("/rubric/suggest", { jd_text: jd });
    if (!resp.ok) {
      note("تعذّر الاقتراح — اكتب المعايير بنفسك.");
      return;
    }
    const data = await resp.json();
    // Wrong-box guard: the model judged this a CV/other, not a JD. Don't fabricate criteria from it.
    if (data.not_a_job_description) {
      note("هذا لا يبدو وصفًا وظيفيًّا (قد يكون سيرة ذاتية). ضَعه في مكانه الصحيح — الوصف هنا، والسِيَر في خانة الملفات.");
      return;
    }
    mustsEl.value = data.must_have_text;
    nicesEl.value = data.nice_to_have_text;
    if (!data.must_have_text && !data.nice_to_have_text) {
      note("لم يُستخرج معيار واضح — اكتب المعايير بنفسك.");
    } else {
      note(
        "هذه مسوّدة — راجِعها وعدّلها؛ القرار لك." +
          (data.truncated ? " (قد تكون ناقصة — أكمِلها.)" : ""),
      );
    }
  } finally {
    suggestEl.disabled = false;
  }
}
