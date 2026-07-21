# 0019 — Binary PDF/DOCX upload: base64 transport + hostile-parser hardening
- Status: **Accepted** — founder-approved ("رح تبدا رفع ملفات PDF/DOCX") and shipped 2026-07-15; implemented in gated slices, browser-verified, and twice red-teamed (see *Implementation & red-team outcome* below)
- Date: 2026-07-14 (proposed) · 2026-07-15 (accepted + shipped)

## Context
ADR-0017 deferred binary CV upload to its own slice with its own ADR + a hard red-team, because it is
the only slice touching security-critical middleware **and** an untrusted-binary parser surface. This
ADR is that design, produced by a 3-perspective workflow (transport / security / simplicity) + an
adversarial synthesis. It is **Proposed**: I did NOT enable an untrusted-binary surface unsupervised.
The parsers already take bytes and already exist behind the registry port; **the only missing piece is
a binary INPUT PATH** from the browser to those bytes.

## Decision (proposed)

1. **Transport: base64-in-JSON, not multipart.** Reuses every existing guard byte-for-byte (loopback
   Origin → per-process CSRF → Content-Length), keeps `api.js`/`postJson` unchanged, adds **zero
   dependencies** (`pypdfium2` + `python-docx` are already deps; multipart would need `python-multipart`,
   blocked by H-8), and keeps CV bytes **in memory** (multipart spools PII to a temp file). Cost: ~33%
   wire inflation — irrelevant on loopback (INV-1). Multipart is a deferred escape hatch if the buffered
   memory profile proves real.

2. **DTO (`schemas.py`): one additive field; presence is the discriminator.** `AnalyzeRequest`/`BatchCvIn`
   gain `content_b64: str | None` (text `content` untouched — every text test passes verbatim); a
   `@model_validator` requires **exactly one** of `content`/`content_b64`. `CreateRubricRequest` stays
   text-only. `MAX_CV_B64_CHARS = 4*((MAX_CV_BYTES+2)//3)` caps the field before any decode is allocated.

3. **Decoded-byte budget, three layers (R-SEC-2):** the DTO char cap, then an edge recheck after
   `base64.b64decode(s, validate=True)` (`len(raw) > MAX_CV_BYTES → reject`), then each parser's own
   byte budget. A drift **test** asserts `schemas.MAX_CV_BYTES == Settings().max_cv_bytes` (an adapter
   must not import bootstrap — import-linter).

   Batch admission now adds a fourth layer: the declared decoded-size sum must not exceed
   `MAX_BATCH_DECODED_BYTES = 50_000_000`. The check runs before any base64 decode; malformed or
   per-CV-oversize items retain their review-row behavior unless the valid aggregate itself is over.

4. **Wire body cap:** `MAX_BODY_BYTES = 512_000_000` is a WIRE-byte budget, not a resident-memory
   guarantee. The Content-Length check rejects a declared-oversize request before reading it; the
   pure-ASGI `BodySizeLimitMiddleware` accounts chunks as they arrive. Its counter is aggregate
   across concurrent requests, so one request or their combined in-flight bodies exceeding the cap
   gets 413. JSON, pydantic, base64-decoded, parser, and model allocations are additional resident
   memory; see Residual Risk 1.

5. **Hostile-parser caps — the security bar (INV-4/7).** Every hostile file must become a **visible
   review row**, never OOM/hang/crash. Status:
   - ✅ **DONE this shift** (independent INV-7 hardening of the shipped parsers): PDF page cap
     (`_MAX_PAGES=200`, before the extraction loop); DOCX bounded decompression (entry-count + ratio
     first gate **and** a capped streaming read of each member so a lying `ZipInfo.file_size` can't
     bypass). Both → `ResourceLimitExceeded` → review row / 413. Tested (201-page PDF, ratio bomb,
     2001-entry zip).
   - ⬜ **Mandatory for the binary slice, not yet done:** an extracted-text ceiling
     (`MAX_EXTRACTED_CHARS = MAX_CONTENT_CHARS`, break accumulation) symmetric with the text path; a
     pinned assertion that python-docx parses with `resolve_entities=False` (XXE/billion-laughs, so a
     dependency bump can't silently re-enable it); the streaming wire cap (item 4).
   - ⬜ **The one honest judgment call — a subprocess sandbox.** The in-process caps bound every
     *algorithmic* bomb, but **cannot** bound a native hang/segfault inside pypdfium2/lxml C code on a
     crafted ≤2 MB / ≤200-page file — uninterruptible from the batch daemon thread on Windows, and a
     segfault kills the **whole server process**, dropping the in-flight batch (violates INV-4 **and**
     INV-5). A thread + `future.result(timeout)` is theatre on Windows. The only honest defense is a
     one-shot **`SubprocessDocumentParser` decorator** wrapping *only the two binary parsers* (text
     stays in-process), `future` killed at `PARSE_TIMEOUT_SECONDS ≈ 10`, carrying only `bytes`/`str` +
     our own `Block` result across the boundary (never unpickling a doc-authored object graph). It is
     pure open/closed composition in `composition.py` — **zero core rework**. **Lead recommendation:
     ship the subprocess IN this slice** — ADR-0017 carved binary out *because* of this native surface;
     shipping without it makes "never crash/hang" literally false.

6. **Frontend:** `index.html accept=".txt,.md,.pdf,.docx"`; `batch.js` branches on suffix
   (`.txt/.md → readAsText`; binary → `readAsArrayBuffer` → a new dependency-free `b64.js` chunked
   encoder, covered by `node --test` per ADR-0018); `api.js` unchanged. A bad/empty binary → `""` → a
   review row (INV-5).

## Consequences / what ships
- Binary CVs reach the existing parsers with **no core/domain change** (R-ARCH-5, open/closed).
- Every hostile file is a visible review row; the batch keeps scoring the rest (INV-4/5).
- New files: `parsing/subprocess_parser.py`; `static/js/b64.js`. Settings gain the cap knobs.
- The full fail-closed test matrix (18 cases) is in the shift synthesis — headline: a **mixed batch**
  (good PDF + zip-bomb DOCX + hanging PDF) → one scored, two UNREADABLE, `done == total`.

## Residual risks the founder must accept to ship
1. **Buffered JSON has bounded inputs, not a 512 MB resident-memory guarantee.** The 512,000,000-byte
   limit is now one aggregate in-flight **wire** budget across concurrent requests. Separately, a
   batch may retain at most 50,000,000 decoded CV bytes; decode-to-runner admission is serialized,
   and the runner admits eight active jobs, so decoded payloads are bounded at `9 * 50,000,000 =
   450,000,000` bytes including the one admission that may receive 429. These bounds overlap in time.
   Resident memory also includes the raw JSON buffer, decoded Python strings, pydantic models,
   temporary codec storage, and parser/model allocations. Their implementation-dependent overhead
   is bounded by the input limits but is not a hard 512 MB ceiling.
2. **A hard low peak-RAM guarantee requires a transport/job redesign.** Streaming multipart (or an
   equivalent framed protocol) must reserve a process-wide byte budget before reading each file,
   feed a bounded queue or private spool one CV at a time, and release reservations after parsing.
   That removes simultaneous raw JSON + Unicode + base64 + decoded copies. Merely changing the
   Content-Type while still materializing the complete batch would not close this residual.
3. A native crash on a crafted file is **low-probability, high-impact** (PDFium/lxml are heavily fuzzed);
   the subprocess sandbox is the mitigation.

## Recommendation
**Ship with the subprocess sandbox included** (items 5's ⬜ list + the sandbox), gated by the full
fail-closed matrix + a hard red-team of the implementation. Without the sandbox, hold — the "never
crash/hang" guarantee is not honest. The parser caps are already done, so the remaining slice is the
input path + text ceiling + XXE pin + streaming cap + the subprocess wrapper + the frontend.

---

## Implementation & red-team outcome (Accepted, shipped 2026-07-15)

Founder approved on 2026-07-15 ("ممتاز الان رح تبدا رفع ملفات PDF/DOCX"). Built in gated vertical
slices, each tested + gated; browser-verified end-to-end (a real PDF uploaded via the UI → a roster
row with `unreadable=0`, i.e. the subprocess parse produced text); then **twice** red-teamed.

**What shipped (all of the recommendation):**
- **Transport / DTO / decoded-byte budget** (item 1–3) as designed: `content_b64`, exactly-one
  discriminator, strict `base64.b64decode(validate=True)`, decoded-byte + text-char budgets.
- **Subprocess sandbox** (item 5's ⬜): `SubprocessDocumentParser` (`spawn` child + `Pipe` +
  `poll(timeout)` + `terminate`) wraps ONLY the native pdf/docx parsers; text stays in-process.
- **Text ceilings + XXE pin** (item 5's ⬜): symmetric extracted-text caps; a behavioural test pins
  that python-docx does not resolve XML entities (a dep bump that re-enables it fails the test).
- **Streaming wire body cap** (item 4): shipped as a pure-ASGI `BodySizeLimitMiddleware`; it now
  accounts the cap across concurrent in-flight requests — see D3 and the follow-up below.
- **Frontend** (item 6): `b64.js` (dependency-free, `node --test`) + `batch.js` suffix branch +
  `index.html accept`.

**S6 red-team of the implementation (6 lenses + adversarial default-refute verify) — 4 confirmed,
all fixed:**
- **D1 (HIGH, INV-4/5):** a non-ASCII `content_b64` raises a plain `ValueError` (not `binascii.Error`)
  and lone-surrogate `content` raises `UnicodeEncodeError` — neither was caught, so `/batch` returned
  500 and dropped every candidate, `/analyze` returned 500. `_cv_bytes` now normalizes both to
  `binascii.Error` → `/analyze` 422, `/batch` review row. *(commit 882bc4d)*
- **D4 (MED, R-PII-1):** FastAPI's default 422 handler echoed the raw CV `input` (and 500-crashed on
  a lone surrogate). A custom `RequestValidationError` handler returns loc+msg only. *(882bc4d)*
- **D3 (LOW-MED, INV-7):** `MAX_BODY_BYTES` was checked only against the Content-Length header — a
  chunked/absent/lying header bypassed it, and this ADR (item 4) + a code comment claimed a
  streaming guard that was never built. Now a real pure-ASGI `BodySizeLimitMiddleware` counts body
  bytes and 413s past the cap; the docs were made honest. *(commit 0cd28f0)*
- **D2 (MED, INV-5):** the pydantic per-field size caps 422'd the whole `/batch` when one CV was
  oversize. Per-CV size enforcement moved into `_cv_bytes` → that CV is a review row, the rest score.
  *(commit 8864af2)*

**Re-red-team of the fixes (4 lenses) — 2 confirmed, all fixed:**
- **F6 (MED, INV-5):** D2 was incomplete — `cv_id`(128)/`filename`(256) caps + the source-xor still
  422'd the whole batch for one long-filename CV (`cv_id = filename + "#" + idx`). `BatchCvIn` is now
  a loose standalone model; exactly-one-source is enforced per-CV in `_cv_bytes`. *(commit 47773f8)*
- **F5 (LOW):** the streaming 413 was mis-logged as `request_done status=400` (the swallowed inner
  response). The middleware now stamps the real client status in the ASGI scope. *(47773f8)*

A final focused adversarial pass on F5/F6 found **zero** new defects.

**Post-review dispositions (founder-confirmed 2026-07-15).** The final focused pass raised two
out-of-scope observations; the founder ruled on both:
- **>500-CV batch → RESOLVED by a hard cap (founder-directed 2026-07-15, commit e97aa9a).** The
  founder chose that the platform simply **refuse** more than `MAX_BATCH_CVS` rather than chunk into
  multiple requests. The cap is single-sourced (server injects it into the page; the UI reads it, so
  the two can't drift) and enforced BEFORE any file is read — an immediate message on file-select and
  a hard `prepare()` gate. In the same change, reading moved from `Promise.all(map(readOne))` (every
  file's bytes in memory at once) to `readFilesSequential` (one at a time), addressing a founder-raised
  memory concern. A full in-count batch that still exceeds the 512MB body budget now gets a
  size-specific 413 message. Red-teamed (3 lenses): 0 confirmed defects. Multi-request chunking to
  raise the 500 ceiling is explicitly NOT planned.
- **413 lacked `X-Request-Id` → FIXED (small observability improvement).** The streaming 413 is sent
  by `BodySizeLimitMiddleware`, bypassing request-logging's header stamping, so a rejected upload was
  the one response a client couldn't correlate. The middleware now reads the same correlation
  contextvar request-logging mints and sets `X-Request-Id` on the 413 (12-hex id, no CV content).
  *(commit 7ec6ad1)*

**2026-07-21 resource-accounting follow-up (GHIRBAL-010, R-SEC-2 / INV-4/5).** A wire-size cap was
incorrectly described as a resident-memory ceiling. The implementation now enforces a
single-sourced `MAX_BATCH_DECODED_BYTES = 50_000_000` before base64 decoding, using declared field
lengths (exact for valid base64, conservative for malformed input). Exceeding the aggregate budget
returns 413 before any CV is decoded. Per-CV malformed/oversize input still becomes one visible
review row, so INV-5 behavior is unchanged. Decode-to-runner admission is serialized, closing the
race where many requests could decode before `BatchJobRunner` applied its eight-job cap. The ASGI
wire counter is process-aggregate for the same reason. Tests pin the exact decoded boundary,
pre-decode rejection, the `9 * 50 MB <= 512 MB` relationship, and concurrent wire admission. The
remaining buffered-representation overhead is stated in Residual Risk 1; only the streaming redesign
in Residual Risk 2 removes it.
