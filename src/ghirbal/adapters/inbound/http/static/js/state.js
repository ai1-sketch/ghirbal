// The assembled criteria, id -> human text, so the evidence panel labels each requirement (not "R1").
// A single shared object: main.js fills it when criteria are assembled, evidence.js reads it. Mutated
// in place (never reassigned) so the imported reference stays live for every consumer.

export const rubricById = {};

export function setRubric(requirements) {
  for (const id of Object.keys(rubricById)) delete rubricById[id];
  for (const r of requirements) rubricById[r.id] = r.text;
}
