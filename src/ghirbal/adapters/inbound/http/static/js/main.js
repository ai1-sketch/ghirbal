// Entry point: wire the one button the page starts from. Everything else is reached through the
// prepare → approve → results flow. Loaded as <script type="module">, so no globals leak.

import { maxBatchCvs } from "./config.js";
import { assertContract } from "./contract.js";
import { prepare } from "./confirm.js";
import { cvsEl, resultEl, suggestEl } from "./dom.js";
import { suggestCriteria } from "./suggest.js";
import { batchCapMessage, overBatchCap } from "./upload.js";

assertContract(); // fail loud at startup if the UI vocab drifted from the server enums (ADR-0018)
document.getElementById("prepare").addEventListener("click", prepare);
suggestEl.addEventListener("click", suggestCriteria);

// Immediate feedback the moment a too-large selection is made — before prepare, before any read.
cvsEl.addEventListener("change", () => {
  const n = cvsEl.files ? cvsEl.files.length : 0;
  if (overBatchCap(n, maxBatchCvs())) {
    resultEl.hidden = false;
    resultEl.innerHTML = "<p class='review'>" + batchCapMessage(n, maxBatchCvs()) + "</p>";
  } else {
    resultEl.hidden = true;
    resultEl.innerHTML = "";
  }
});
