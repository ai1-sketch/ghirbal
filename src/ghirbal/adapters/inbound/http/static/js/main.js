// Entry point: wire the one button the page starts from. Everything else is reached through the
// prepare → approve → results flow. Loaded as <script type="module">, so no globals leak.

import { assertContract } from "./contract.js";
import { prepare } from "./confirm.js";

assertContract(); // fail loud at startup if the UI vocab drifted from the server enums (ADR-0018)
document.getElementById("prepare").addEventListener("click", prepare);
