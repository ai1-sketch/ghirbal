# Data lifecycle — what Ghirbal stores, where, for how long, and how to erase it

Ghirbal is **local and offline** (INV-1): nothing leaves the device. This document makes the
privacy promise concrete — it names every place candidate data comes to rest and the one action
that erases a record.

## What is stored

- **Scorecards** — the durable result of screening one CV against one approved rubric. A scorecard's
  payload includes the **evidence quotes** anchored to the CV's text blocks (INV-3). Those quotes
  are lifted verbatim from the CV, so **a scorecard is CV PII** and must be treated as such
  (R-PII-1). Scorecards are otherwise append-only and immutable (R-DATA-2); deletion is the one
  exception (below).
- **Rubrics** — the human-approved screening criteria and the JD context, keyed by a content hash.
  These are the recruiter's own text, not the candidate's.
- **Nothing else about a CV is persisted.** The raw uploaded bytes and the extracted CV text are
  held only in memory for the duration of a request/batch; they are never written to disk. CV
  content is never written to logs (R-PII-1, ADR-0020) — logs carry ids, categories, and counts
  only.

## Where it lives

Everything is under one per-user **application-data directory** (`data_dir`), never beside the
executable or in the current working directory (R-CFG-1):

- Windows: `%LOCALAPPDATA%\Ghirbal`
- Linux: `$XDG_DATA_HOME/Ghirbal`, else `~/.local/share/Ghirbal`
- macOS / a stock shell: `~/.local/share/Ghirbal`

Inside `data_dir`:

| Path | Contents |
| --- | --- |
| `ghirbal.db` | the SQLite database — scorecards (CV PII) and rubrics |
| `ghirbal.db-wal`, `ghirbal.db-shm` | the write-ahead log and shared-memory index (R-DATA-3); a committed change may live briefly in the WAL before it is checkpointed into `ghirbal.db` |
| `ghirbal.db.pre-v<N>.bak` | a pre-migration backup taken automatically before a schema upgrade — a **full copy** of the database as it was, including any scorecards it then held |
| `logs/ghirbal.log` (+ rotated `.1`…`.3`) | operational logs — ids/categories/counts only, never CV or rubric content |

## How long it is kept

Scorecards and rubrics are kept **until they are deleted**. There is no automatic expiry or
retention window — a local single-user tool keeps data until the operator removes it. The WAL is an
implementation detail of durability, not separate retention: it is folded into `ghirbal.db` at
checkpoint. The `.pre-v<N>.bak` backups persist until the operator removes them (see below).

## How to erase it

- **Delete one candidate's record** — `DELETE /scorecard/{scorecard_id}`. This physically removes
  the row (and therefore its evidence quotes) from `ghirbal.db`; the change is committed to the WAL
  and checkpointed into the main file. The endpoint answers **204** when a record was erased and
  **404** when there was none (idempotent — deleting the same id twice is a clean 404, never an
  error). It is a mutation on PII, so it requires the per-launch session credential and a loopback
  origin like every other write (R-SEC-1).
- **Erase everything** — with the app stopped, delete the whole `data_dir` folder (or just
  `ghirbal.db`, its `-wal`/`-shm` siblings, **and every `ghirbal.db.pre-v<N>.bak`**). Deleting only
  `ghirbal.db` leaves any pre-migration backup behind — a `.bak` can still contain scorecards, so
  erase the backups too. A fresh start recreates an empty database on next launch.

> A single-row `DELETE` removes the live record. A pre-migration `.bak` is a point-in-time copy that
> may still hold a scorecard you later deleted from the live database; to erase a candidate
> *completely* you must remove the backups as well.
