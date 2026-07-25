// The Py↔JS contract guard (ADR-0018). The server injects its Band/Verdict enum values into the page;
// this checks the UI's label vocabulary (vocab.js) covers every one of them at load. A band/verdict
// the server added or renamed but the UI forgot to mirror throws HERE, loudly — never a silent drift
// where a candidate lands in the wrong section or shows a raw enum string.

import { BAND_AR, CATEGORY_GROUPS, SECTIONS, SOURCE_AR, VERDICT_AR } from "./vocab.js";

function injected(name) {
  const el = document.querySelector('meta[name="' + name + '"]');
  const raw = el && el.content ? el.content : "";
  // Fail LOUD on a missing/empty meta, like config.js's _intMeta (ADR-0018): an empty vocabulary
  // would let every assertContract loop pass vacuously, silently disarming the load-time drift
  // guard exactly when a template refactor stopped injecting an enum — the failure it exists to catch.
  if (!raw) throw new Error("contract drift: '" + name + "' vocabulary meta is missing or empty");
  return raw.split(",");
}

export function assertContract() {
  for (const b of injected("ghirbal-bands")) {
    if (!(b in BAND_AR)) throw new Error("contract drift: band '" + b + "' has no label in vocab.js");
    const sections = SECTIONS.filter((s) => s.bands.includes(b));
    if (sections.length !== 1) {
      throw new Error("contract drift: band '" + b + "' must be in exactly ONE section, got " + sections.length);
    }
  }
  for (const v of injected("ghirbal-verdicts")) {
    if (!(v in VERDICT_AR)) {
      throw new Error("contract drift: verdict '" + v + "' has no label in vocab.js");
    }
  }
  const categoryKeys = CATEGORY_GROUPS.map((g) => g.key);
  for (const c of injected("ghirbal-categories")) {
    if (!categoryKeys.includes(c)) {
      throw new Error("contract drift: category '" + c + "' has no group in vocab.js");
    }
  }
  // `in`, not truthiness: the "typed" badge is deliberately the empty string (no badge), so it must
  // still be a KEY here — else a real source value could silently render as a raw enum string.
  for (const s of injected("ghirbal-sources")) {
    if (!(s in SOURCE_AR)) {
      throw new Error("contract drift: source '" + s + "' has no badge in vocab.js");
    }
  }
}
