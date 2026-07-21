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
only `ADD COLUMN`. SQLite backfills existing rows with the stable local owner. The migration has no
foreign key, index, table rebuild, or `foreign_keys=OFF` interval.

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
- Rebuild the rubric table around a composite primary key now -- rejected as speculative multi-user
  implementation rather than the required seam.

## Consequences
The single local user keeps the same records across launches, and a future auth/shared-store
adapter can inject a different key without changing scoring, serialization, hashes, use-cases, or
ports.

One asymmetry is intentionally recorded for that future work: `scorecards` uses a UUID primary key,
so owners do not collide. `rubrics.version` is currently the sole primary key and is a content hash,
so two future owners storing identical rubric content would collide. When authentication lands, a
forward migration must rebuild `rubrics` with `(version, owner_key)` as its composite primary key;
SQLite cannot alter a primary key in place. That rebuild is not needed or implemented for today's
single stable owner.
