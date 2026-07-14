// Entry point: wire the one button the page starts from. Everything else is reached through the
// prepare → approve → results flow. Loaded as <script type="module">, so no globals leak.

import { prepare } from "./confirm.js";

document.getElementById("prepare").addEventListener("click", prepare);
