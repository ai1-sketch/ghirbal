# 0028 -- Owner/session storage seam
- Status: Accepted
- Date: 2026-07-21

## Context
ADR-0011 and R-ARCH-12 require storage to retain an explicit owner/session seam even while Ghirbal
ships as a single-user local application. Without that routing key, adding authentication or a
shared store later would require changing the domain and rewriting every durable table.

The current identity must also preserve INV-6 comparability across launches. A per-launch session
identifier would make existing records disappear after every restart, while an OS username is
unstable, leaks host identity, and does not represent an application owner.

## Decision
SQLite schema v4 adds `owner_key TEXT NOT NULL DEFAULT 'local'` to `scorecards` and `rubrics` using
only `ADD COLUMN`; SQLite backfills existing rows with the stable local owner. Schema v5 then
rebuilds `rubrics` with the composite primary key `(owner_key, version)` -- necessary because the
table is keyed by the content-hash `version`, so `owner_key` alone could not isolate two owners that
stored identical content (the second `INSERT OR IGNORE` collided on the key and was silently
dropped). `scorecards` needs no rebuild: its UUID primary key never collides across owners. No
foreign key, view, or trigger references `rubrics`, so its v5 `DROP`/rebuild is safe, and the whole
upgrade is atomic (one transaction; a crash rolls back to no stale `rubrics_v5`).

`LOCAL_OWNER = "local"` is defined once by the persistence connection adapter and injected by the
composition root into both SQLite adapters. It is deliberately not a `Settings` field: ambient
configuration must not forge identity. Repository constructors accept an owner key while the
released application ports remain unchanged.

The key is operational routing metadata, like a row id or creation timestamp. It is not part of a
`Scorecard` or `Rubric`, stored payload JSON, serialization shape, rubric version, provenance, or
content hash. Reads and approval updates include the injected owner and fail closed when another
owner's row is addressed.

## Alternatives considered
- Use a per-launch session id -- rejected because records would not remain comparable or reachable
  across launches (INV-6).
- Use the OS username or a `GHIRBAL_*` setting -- rejected because host identity is neither stable
  application identity nor a trustworthy routing signal.
- Add owner fields to domain objects or port methods -- rejected because routing is an adapter
  concern and would modify frozen core interfaces (R-ARCH-1/10/12).
- Ship only the `owner_key` column and defer the rubric composite key -- initially chosen, then
  reversed after red-team review (Codex + correctness lens): the column alone left the rubrics seam
  inert (a second owner's identical content collided on the content-hash primary key), so v5
  completes it now, while the table is empty and the rebuild is risk-free, rather than under real
  multi-owner data later. This is the seam R-ARCH-12 requires, not speculative multi-user machinery
  (owner resolution, auth, and session->owner mapping remain deferred).

## Consequences
The single local user keeps the same records across launches, and a future auth/shared-store
adapter can inject a different key without changing scoring, serialization, hashes, use-cases, or
ports.

Both durable tables are now owner-isolated end to end: `scorecards` by its UUID primary key plus
owner-scoped reads, `rubrics` by the v5 composite `(owner_key, version)` key plus owner-scoped
reads/approval. A future auth/shared-store adapter injects a different key with no further schema
change -- the seam is complete, not half-built.

Each real upgrade first writes a `<db>.pre-v<N>.bak` SQLite backup next to the database (R-DATA-1).
That file is a full copy and therefore carries CV PII; like the database it is local-only and never
leaves the device (INV-1), but it persists on disk until removed. It is deliberately NOT auto-deleted
-- a failed or re-attempted migration must be able to restore from it -- so operators handling
sensitive data should delete stale `.pre-v*.bak` files once an upgrade is confirmed good.
