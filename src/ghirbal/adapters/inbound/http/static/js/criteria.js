// Pure guidance (ADR-0022): does the must-have box look like a pasted job description rather than
// hand-typed criteria? This NEVER blocks and NEVER touches the model — it only nudges the human
// toward the dedicated الوصف الوظيفي box, because pasting a whole JD as must-haves is exactly the
// mistake that turned a 42-line JD (headers, the title, "a plus" items) into 42 mandatory criteria.

// Markdown/list structure at the start of a line: a heading (#), a bullet (* - •), or "1." / "1)".
const STRUCTURE = /^\s*(#{1,6}\s|[*\-•]\s|\d+[.)]\s)/;
// More lines than anyone hand-types as atomic criteria — a real must-have list is a handful.
export const MANY_LINES = 15;

export function looksLikeJdPaste(text) {
  const lines = String(text || "")
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean);
  if (lines.length > MANY_LINES) return true;
  return lines.some((l) => STRUCTURE.test(l));
}
