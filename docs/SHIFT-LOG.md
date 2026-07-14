# Autonomous shift log — acting maintainer

The founder handed operational authority for a ~15-hour window (started 2026-07-14 evening) and is
unreachable. This log records every significant decision, its rationale, the alternatives weighed, and
the risks reviewed — so the founder can resume without gaps. Binding rules unchanged: `AGENTS.md` +
`CODING_STANDARDS.md`; read-first/evidence-based; red-team every decision; keep `main` releasable; the
whole gate must pass before any change; no new dependency (founder away → stdlib only, H-8).

## Standing decisions for the shift

- **Commit cadence:** clean single-concern commits to `main` (the established workflow this project uses;
  the founder reviews commits directly). No push to any remote, no PRs — nothing outward-facing without
  the founder (and the project is offline anyway). *Alternative:* a feature branch — rejected because the
  whole session has worked on `main` and the founder expects to review `main` commits.
- **Scope discipline:** do the explicitly-requested work first (red-team the last change; add logging),
  then only SAFE, high-value improvements. Anything that widens the security/attack surface while the
  founder is away needs an unusually high bar (see Binary upload below).
- **Every decision** goes through: read the real code → design (multi-perspective incl. Fable on
  architectural calls) → red-team → implement → full gate → document here.

## Plan (priority order)

1. **Red-team the last change** (front-end hardening, ADR-0018) — explicit ask. Fix confirmed findings.
2. **Comprehensive logging** (explicit deliverable) — design (workflow + Fable + design red-team) → ADR
   → implement → red-team. Stdlib only. Hard bars: INV-9 (never log CV content), INV-1 (local only),
   bounded growth (R-SEC-2), fail-closed events visible, no noise.
3. **Reassess** the whole picture, close safe gaps, keep quality rising, document here.

## Decision: defer binary CV upload (Phase 3.5) — do NOT ship it unsupervised

Phase 3's design (ADR-0017) deferred PDF/DOCX upload to its own slice with its own ADR + a HARD red-team
because it is the only slice that touches security-critical middleware AND opens an untrusted-binary
parser surface (zip-bomb DOCX, PDF resource exhaustion, base64/Content-Length budget interaction).
- **Decision:** I will NOT ship binary upload during this unsupervised window. I will, if time allows,
  produce the ADR + a design + a hard red-team analysis so it is *ready for the founder to approve*, but
  turning on an untrusted-binary attack surface with no one to catch a mistake is exactly the kind of
  irreversible-risk call that should wait for sign-off.
- **Rationale:** "leave no gaps" is weighed against "within the rules/principles" and "don't introduce a
  decision that violates the standards." The standards themselves gate this slice. Text CVs already
  deliver full current value.
- **Risk if wrong:** the founder wanted it done now → mitigated by having it fully designed + red-teamed
  and ready to enable.

## Timeline / entries

- **T0** — Oriented: working tree clean at `8ac476c`. Launched (a) the front-end-hardening red-team and
  (b) the logging-design workflow (map → proposals incl. Fable → adversarial synthesis) in parallel.
  Created this log.
- **T1 — Red-team of the last change (front-end hardening, ADR-0018): 2 raw, 0 confirmed. CLEAN.**
  4 lenses (security/correctness/privacy/simplicity) + adversarial verify. Security, correctness, and
  privacy found nothing. Two simplicity findings, both refuted and I re-checked and agree:
  (1) *"runtime `assertContract()` is redundant and fails into a silent dead UI"* — backwards: it
  **throws loudly** on drift (INV-4-compliant), only on drift CI already catches; runtime+CI is
  defense-in-depth. (2) *"the served `static/js/package.json` is a leak"* — inert `{"type":"module"}`,
  no secret, and required for `node --test` to parse the modules. No code change needed.
  *Considered, not actioned (YAGNI):* making `main.js` show a user-visible banner instead of a
  console-only throw on drift — it only triggers on a CI-caught dev error, so not worth the code.
