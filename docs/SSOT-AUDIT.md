# Single Source of Truth — audit & enforcement

_Audited 2026-07-15 (64-agent multi-lens sweep + adversarial verify); remediated in three gated
phases. This is the durable record of what is single-sourced and **how each is enforced**, so a
future dev can keep it that way._

## Principle
A value or definition used in more than one place must have **one home**; every other use
**imports, injects, or derives** it. Where the architecture forbids a shared import (import-linter
layers) or the boundary is inherently duplicated (Python↔JS over HTTP), a **guard test** stands in
so drift fails CI, never the browser.

## Enforced single sources

| What | One home | How every other use gets it | Guard |
|---|---|---|---|
| CV byte budget `MAX_CV_BYTES` | `domain/limits.py` | imported by schemas, Settings, all 3 parsers | import (structural) |
| CV text ceiling `MAX_CV_TEXT_CHARS` (200 000) | `domain/limits.py` | imported by schemas (`MAX_CONTENT_CHARS`), pdf, docx | import (structural) |
| Loopback hosts | `domain/limits.py` `LOOPBACK_HOSTS` | Settings `_BROWSER_HOSTS`/`_LOOPBACK`, app `_DEFAULT_HOSTS` | import (structural) |
| SQLite connect + pragmas + migrations | `persistence/connection.py` `open_connection()` | both SQLite stores call it | import (structural) |
| Parse timeout | `Settings.parse_timeout_seconds` | injected by composition; the parser has **no default** (required arg) | structural (no copy to drift) |
| Model-output JSON keys | `scoring_grammar.py` `KEY_*` | the grammar builds from them; `score_cv` imports them | import (structural) |
| Band / Verdict vocabulary | server enums | injected into the page; JS reads meta | `contract.js` at load + `test_frontend_contract.py` |
| `RequirementCategory` | server enum | injected; `contract.js` validates `CATEGORY_GROUPS` and `wizard_view.js` renders it (defined once in `vocab.js`) | `contract.js` + `test_frontend_contract.py` |
| Per-batch cap `MAX_BATCH_CVS` | `schemas.py` | injected; the UI reads it | `test_frontend_contract.py` |
| Batch job status | `JobStatus` enum (`batch_runner.py`) | server sets from it | `test_js_contract.py` (JS literals ⊆ enum) |
| HTTP route paths | FastAPI decorators | JS `fetch`/`postJson` literals | `test_js_contract.py` (JS paths ⊆ real routes) |
| Response-DTO field names | pydantic DTOs | JS reads by literal key | `test_js_contract.py` (each field read-by-JS or on a server-only allowlist) |

Structural = a rename simply won't compile/run because there is only one definition. The rest are
inherently-duplicated boundaries where a **test** turns silent drift into a red build.

## What was fixed (three phases)
- **Phase 1 (`1cdaf7f`) — Python-internal:** hoisted the byte/text budgets, the loopback list, and
  the model-output keys to one home; extracted `open_connection()`; removed dead defaults (the
  pdf/docx 5 MB default — always overridden to 2 MB — and the subprocess timeout default).
- **Phase 2 (`de0d724`) — Py↔JS enums:** `RequirementCategory` now uses the inject-and-validate
  pattern (was a `confirm.js` hardcode); `JobStatus` enum replaced three bare status literals.
- **Phase 3 (`abadbbf`) — Py↔JS contract test:** `test_js_contract.py` pins route paths, status
  values, and DTO field names — the no-build-friendly guard instead of codegen.

## Deliberately NOT single-sourced (with reason)
- **SQLite column names** appear in the DDL and the INSERT/SELECT. Left as-is: a rename raises
  `sqlite3.OperationalError` on first use (fail-loud) and is covered by persistence tests — protected,
  not silent.
- **`_JS_IGNORES` allowlist** in `test_js_contract.py` lists response fields the browser intentionally
  does not read (provenance, coverage detail, etc.). Adding a server-only field is a conscious one-line
  edit — that explicitness is the point.
- **The prompt asset** (`judge.v2.txt`) names the verdicts in its English instructions; the grammar
  derives them from the `Verdict` enum. The prose can't import the enum; it is documentation the model
  only *steers* by (the grammar is the hard constraint), so a mismatch cannot produce an invalid verdict.

## How to keep it
Add a shared value to its one home and import it. If you must cross an inherent boundary (a new route,
a new DTO field the JS reads, a new enum the UI shows), extend the matching guard in
`test_js_contract.py` / `test_frontend_contract.py` / `contract.js` in the same change — the tests will
remind you.
