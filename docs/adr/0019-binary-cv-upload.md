# 0019 — Binary PDF/DOCX upload: base64 transport + hostile-parser hardening
- Status: **Proposed** (awaits founder sign-off — designed + red-teamed during the autonomous shift; NOT yet shipped)
- Date: 2026-07-14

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

4. **Wire body cap:** replace the ~400 MB formula with a **flat `MAX_BODY_BYTES = 512_000_000`**, and
   enforce it BOTH by the Content-Length header (fast path, exists) AND by a **streaming counter** in
   `guards` (`async for chunk in request.stream(): ... > cap → 413`) that closes the verified gap where
   a chunked/absent/lying Content-Length skips the header check (`app.py:106`). *(Defense-in-depth: the
   Origin+CSRF gate already fronts this, so only the real frontend or a token-holding local process
   reaches it — see Residual Risk 2.)*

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
1. **Buffered-body peak memory.** base64-in-JSON buffers the whole body (≤512 MB) + pydantic strings +
   decoded bytes — peak ≈ a small multiple of 512 MB, bounded and fail-closed but not streamed. Accept;
   multipart/streaming is the named escape hatch.
2. **The chunked-body wire cap is defense-in-depth, not a critical hole** — Origin + per-process CSRF
   are checked before buffering, so reaching an unbounded buffer needs a valid token = the real
   frontend (or a local attacker who already stole it). Do not let its "critical" framing displace the
   parser caps + subprocess, which address the in-threat-model hostile-file surface.
3. A native crash on a crafted file is **low-probability, high-impact** (PDFium/lxml are heavily fuzzed);
   the subprocess sandbox is the mitigation.

## Recommendation
**Ship with the subprocess sandbox included** (items 5's ⬜ list + the sandbox), gated by the full
fail-closed matrix + a hard red-team of the implementation. Without the sandbox, hold — the "never
crash/hang" guarantee is not honest. The parser caps are already done, so the remaining slice is the
input path + text ceiling + XXE pin + streaming cap + the subprocess wrapper + the frontend.
