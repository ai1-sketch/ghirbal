// Shared DOM handles + tiny element helpers. Element refs resolve at module load, which (for a
// type="module" script — deferred by default) runs after the HTML is parsed.

export const jdEl = document.getElementById("jd");
export const suggestEl = document.getElementById("suggest");
export const suggestNoteEl = document.getElementById("suggest-note");
export const mustsEl = document.getElementById("musts");
export const nicesEl = document.getElementById("nices");
export const cvsEl = document.getElementById("cvs");
export const confirmEl = document.getElementById("confirm");
export const resultEl = document.getElementById("result");

export function chip(cls, text) {
  const span = document.createElement("span");
  span.className = "chip " + cls;
  span.textContent = text;
  return span;
}
