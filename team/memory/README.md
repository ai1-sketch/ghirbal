# Team memories

One short memory per specialist role, so a stateless agent "remembers" when re-convened. Governed by the memory protocol in [`../CHARTER.md`](../CHARTER.md).

## Rules
- **One file per role:** `team/memory/<agent-id>.md` (e.g. `backend-engineer.md`).
- **≤ ~30 lines.** If it grows, prune to a rolling summary.
- **Operational only:** decisions this role made, patterns/conventions it owns, open threads, last context. **Not** product truth.
- **Link, don't copy** (`DOC-1`): point to `docs/…` and `CODING_STANDARDS.md`; never duplicate them. Global truth = [`../../docs/STATE.md`](../../docs/STATE.md) + the constitution.
- **Created lazily:** a role's memory is written the first time it does real work — empty stub files are not kept here.

## Template
```
# <Role> — memory
_Updated: YYYY-MM-DD_

## Mandate (1 line)
<what I own>

## Decisions / patterns I've set
- <e.g. "adapters return frozen DTOs; errors as typed categories (R-CODE-2/3)">

## Open threads
- <what's unresolved for me>

## Last context
<the one paragraph I need to resume where I left off; links to the relevant ADR/doc>
```
