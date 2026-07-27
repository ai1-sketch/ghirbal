# 0026 — Document integrity: the server decodes, and text a human can't see is flagged

- Status: **Accepted — SHIPPED (2026-07-17)** on branch `wizard-and-classifier-hardening`.
- Date: 2026-07-17
- Precision amendment: 2026-07-22 (GHIRBAL-014 DOCX colour; GHIRBAL-028 decode ceiling re-measured).
- Builds on: INV-4 (fail closed to review, never a silent score), INV-5 (never auto-reject), INV-9
  (untrusted input), ADR-0012 (parser adapters), ADR-0025 (injection detection).

## Context

Two findings, both about **what the document really is** rather than what its characters say.

**1. The browser was decoding CVs — and lying about it.** `FileReader.readAsText()` assumes UTF-8 and
(per the W3C File API + WHATWG Encoding spec) uses `fatal:false`, so it **silently substitutes U+FFFD**
instead of failing. An Arabic CV saved by Notepad as "ANSI" — **cp1256, the Windows default for Arabic
until Win10 1903 (2019)**, so still common in real files — arrived as pure `����` garbage, was
non-empty, and got **scored ~0% with no error at all**. The server's strict-UTF-8 decode never ran,
because for `.txt/.md` the client sent an already-decoded string. A silent wrong score, aimed squarely
at our own Arabic users: an INV-4 violation and a fairness failure. (Found only because the founder
refused "it's a Windows tooling artifact" as an answer — it wasn't.)

**2. We had no defense against the attack that actually happens.** A study of **196,682 real resumes**
found ~1% carry hidden prompt injections — and **>90% of those are hidden CONTENT** (fabricated skills
and experience to game matching), not instructions. Text-level sanitization is blind to it *by
definition*: the characters are perfectly ordinary; only their **painting** is invisible (white-on-white,
0-1pt, off-page, invisible render mode). No injection classifier in any language detects this class.

## Decision

**1. The SERVER is the only decoder.** The client sends every file as raw bytes (`content_b64`);
`readAsText` is gone. `TextDocumentParser._decode` runs the industry-standard waterfall (chardet's own
pipeline, BeautifulSoup's UnicodeDammit, Apache Tika all do this): **BOM → UTF-8 → the legacy Windows
code pages our market actually uses → else fail closed**. Legacy choice is by **script**, not by decode
error (cp1252 maps nearly every byte, so an error can't be the test): cp1256 wins only when its decode
contains **3+ consecutive Arabic-script code points**. Three is measured: four mangles the common Gulf
names علي/عمر/نور; two mangles or false-reviews legitimate cp1252 names such as `Þór Sigríðsson`, whose
bytes appear under cp1256 as paired Arabic code points. NUL bytes (a BOM-less UTF-16, which decodes as
*valid* UTF-8 into mojibake) fail closed rather than being guessed. We did **not** add
`charset-normalizer`: the targeted Arabic/Western waterfall covers our market with no dependency.

GHIRBAL-028 re-measured the tempting "review when both legacy decodes look plausible" alternative.
Both decodes are valid in all four labelled classes, and the difference is exactly two high bytes for
the short-Arabic residual. A two-code-point ambiguity gate therefore also reviews the legitimate
Western pair above; requiring a more material difference misses the residual, while counting high
bytes reviews accent-rich Western CVs. The precise, low-false-review choice is consequently **no
runtime change**: keep threshold 3 and honestly retain the isolated ≤2-code-point residual. Its Latin
body remains intact and scoreable; the short token is cp1252 mojibake. This is a measured ceiling, not
a claim that the decode is correct.

**2. Hidden-text detection at extraction, via PyMuPDF.** The PDF adapter now flags text a human cannot
read → `injection_suspected` → `needs_review` (a flag, never a reject — INV-4/5):
- **tiny font** (<4pt — real body text is 8-12pt, fine print ≥5pt),
- **text painted in its own LOCAL background colour** — *not* "near white". A designer CV with a dark
  sidebar and white text is legitimate and must not flag, so we sample what is actually painted under
  each span (one small raster per page) and compare. "White" is never the test.
- **invisible or faint paint** -- a span's EFFECTIVE contrast (colour distance x opacity) below the
  visibility floor: covers render modes 3/7, a transparent/near-transparent fill, and
  same-as-background colour in one measure,
- off-page bbox (belt-and-braces: see below).

**3. DOCX direct-colour detection mirrors the PDF visibility floor without pretending to render.** A
non-empty run is colour-hidden only when all of these are true:

- its colour is direct explicit RGB (theme and unset/inherited colour are not evidence),
- its summed RGB distance from the default white page is **<24** (the PDF threshold, not a new magic
  number; `F8F8F8` has distance 21 and flags, `F7F7F7` has distance 24 and stays clean), and
- the nearest directly-resolvable run/paragraph/cell `w:shd` fill or explicit page background is also
  <24 from the ink. With no such paint, the ordinary DOCX default is white. A contrasting dark fill
  stays clean, so designer sidebars/cells do not become review noise.

Only an explicit hex fill with no pattern is treated as resolved. Theme, automatic, patterned, or
malformed encountered background paint abstains (no colour flag), favouring a false negative over a
false review. Shading found anywhere in the applicable character/paragraph/table style chain also
abstains: python-docx cannot reliably apply Word's conditional table-style compositing, but it can
tell us the background is not safely assumed white. Direct or style-inherited Word highlight also
abstains for the same reason. This cheap structural pass still cannot resolve style-inherited run
colour, arbitrary non-white same-colour ink, drawing-canvas compositing/occlusion, or text boxes;
drawing text is not extracted. Direct vanish/specVanish, sub-4pt,
header/footer/table, and hyperlink-run coverage remains unchanged.

**4. PyMuPDF replaces pypdfium2** (now removed — it was left an unused dependency). pypdfium2 exposes
position but not per-span font size/colour outside undocumented ctypes, and no layer info; PyMuPDF
gives `size`/`color`/`bbox` per span in one call. **License: AGPL-3.0** (dual with Artifex commercial)
— compatible with our AGPL-3.0. All PyMuPDF use stays isolated in the one adapter (R-ARCH-1), which is
what made the swap contained; it still runs inside the hard-timeout subprocess (crafted-file safety).

## Consequences

- A legacy Arabic CV is now **read correctly** instead of silently scored on `����`. This is the most
  user-affecting bug found in the whole red-team, and it was not an injection at all.
- The >90% real-world attack class (hidden content) is now surfaced to the human, closing the gap that
  no classifier — in any language — addresses.
- **Verified and worth knowing:** off-page text IS written into the content stream but our extractor
  **never reads it**, so that payload cannot reach the model at all — the attack fails by construction.
  The bbox check is kept as belt-and-braces against a future extractor change; the test pins the
  behaviour we rely on.
- Measured PDF precision guard: a plain black-on-white CV and a dark-background/white-text designer CV
  both stay clean; white-on-white, 1pt and invisible-render text all flag.
- Measured DOCX precision guard: white-on-default-white and `F8F8F8` flag; direct dark-on-white,
  `F7F7F7` at the strict boundary, theme colour, and white on direct dark paragraph **and** cell fills
  or style-inherited dark shading stay clean. The hidden text is retained for review (INV-5), and all
  earlier hidden vectors remain green.
- GHIRBAL-028 labelled outcomes: pure cp1256 Arabic → Arabic/no review; pure cp1252 accented Latin →
  Western/no review; mixed Gulf cp1256 → both scripts/no review; Latin CV plus isolated `جو` → intact
  Latin body plus documented `Ìæ` residual/no review. Thus the re-measurement adds **zero** false
  reviews and does not disguise the one wrong short-token decode.
- Honest limits: true steganographic hiding, homoglyph swaps, and rendered-vs-extracted OCR comparison
  (PhantomLint/VDA-style, ~25-45s/doc) are NOT implemented — our checks are the cheap structural
  cascade (~ms), which the same study measured at 86.1% precision. A scanned-image CV still fails
  closed (ADR-0006).

- **Wave 3 hardening + the occlusion ceiling.** The hidden-text checks were rewritten to a single
  EFFECTIVE-contrast test per span (colour distance x opacity), closing a render-mode-7 (clip)
  evasion and the sub-threshold-alpha class the old `Tr 3`-only bbox check missed; the bbox-log scan
  was dropped (it was an op-count DoS on a vector-fill page), and an oversized MediaBox / any
  detector fault now fails CLOSED to review. The one documented CEILING is **occlusion**: text drawn
  then covered by a later OPAQUE object (a white box/image) reads the cover as its background and
  looks "visible". A render-diff detector would close it but false-flags sparse legit glyphs
  (bullets/punctuation), so it is recorded as a known limitation (pinned in
  `test_KNOWN_LIMIT_text_occluded_by_an_opaque_cover_is_not_caught`), not silently claimed closed;
  INV-2/INV-3 + human review (INV-5) bound the blast radius to a plainly-stuffed CV reaching the
  model unflagged. This ceiling is a TRACKED OPEN R-SEC finding (disposition **fix**, owner: the
  vision/OCR milestone; hard tripwire in REMEDIATION-PLAN-2), NOT an accepted limitation -- the
  real fix is a channel comparator (extracted-text vs rendered/OCR pixels); the measured-first
  interim candidates are a z-order paint-order check and evidence-crop rendering, never the
  fragile render-diff proxy. Cost of the fix: an OCR'd/searchable scanned CV (a full invisible text layer
  under an image) now always routes to review -- unverifiable text, the safe direction, until
  vision/OCR-match support lands.
