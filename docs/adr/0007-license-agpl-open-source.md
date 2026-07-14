# 0007 — License: AGPL-3.0, free & open-source
- Status: Accepted
- Date: 2026-07-13

## Context
Ghirbal is not a business; success is adoption, not revenue. It should be free and open for anyone to use and modify, and its "cause" (transparency, candidate dignity, data sovereignty) should be protected.

## Decision
License the whole project under **AGPL-3.0**. Free and open-source; not for sale. AGPL's copyleft (modifications and deployed/network use must share source) matches the "open for all to modify" intent and lets us keep dependencies like PyMuPDF without a permissive-license constraint.

## Alternatives considered
- **Permissive (MIT/Apache):** would require replacing AGPL deps (e.g., PyMuPDF) and lets closed forks strip the ethics. Rejected in favor of copyleft.
- **A restrictive "ethical" license:** would exit the open-source definition and fragment adoption. Rejected.

## Consequences
- All bundled components must be AGPL-compatible (enforced by a CI license gate) and shipped with SBOM + notices + the corresponding source (R-PKG-2).
- AGPL can create procurement friction at some enterprises — document the legal reassurance (internal use does not trigger source-distribution) on the front page.
- The charter can't be license-enforced; the real safeguards live in the code (INV-5) and the public stance.
