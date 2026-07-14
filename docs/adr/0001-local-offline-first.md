# 0001 — Fully local & offline (data sovereignty)
- Status: Accepted
- Date: 2026-07-13

## Context
CVs in the Gulf carry highly sensitive data (passports, salaries, photos, IDs). Gulf data-protection regimes (UAE PDPL, DIFC/ADGM, Saudi PDPL) restrict cross-border transfer, and organizations distrust uploading candidate data to foreign clouds. This distrust is the project's single biggest wedge.

## Decision
Ghirbal runs **fully local and offline**. The AI model and all CV data stay on the customer's machine. No cloud, no external APIs, no telemetry, no phone-home. This is enforced in code as invariant **INV-1**.

## Alternatives considered
- **Cloud SaaS** — easiest to use and allows a bigger model, but breaks the core privacy promise and changes the whole legal/compliance/cost picture. Rejected.
- **In-region cloud** — answers residency for some buyers but is still a third-party processor; loses the "nothing leaves" absolute. Rejected as the core (may note as a non-goal).

## Consequences
- The privacy promise becomes architectural (true by construction), not a policy claim.
- Constrains us to a small local model on modest hardware (see ADR-0003) and to no server-side learning loop / telemetry.
- Turns the vendor into a mere software licensor; the customer stays the sole data controller.
