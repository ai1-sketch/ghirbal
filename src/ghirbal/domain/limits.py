"""Shared budgets + policy values, defined ONCE so every layer imports the same number (no drift).

Pure literals — this module imports nothing, so it stays domain-pure (import-linter). It exists
because the same budget was previously copied into the DTOs, the parsers, and Settings; a change in
one place silently diverged from the others. Now there is one source (SSOT audit, 2026-07-15).
"""

from __future__ import annotations

# CV size budgets (R-SEC-2), imported by the HTTP DTOs, every parser, and Settings.
MAX_CV_BYTES = 2_000_000  # raw CV byte budget
MAX_CV_TEXT_CHARS = 200_000  # CV text ceiling — the upload-text cap AND each parser's extracted cap
# Block-count ceiling (R-SEC-2): the byte/char caps bound total SIZE, not the number of blocks — a
# 200k-char CV of one-character lines yields ~99k blocks, and each block is a GBNF alternative + an
# O(requirements x blocks) worst-case term, so the per-CV grammar/allocation can balloon and stall
# the shared llama-server for a whole batch. A real CV is a few hundred lines; 4000 is ~10x the
# largest plausible one, so an over-count CV fails closed to a review row like the other caps.
MAX_CV_BLOCKS = 4_000

# Requirement-count ceiling (R-SEC-2): scoring grammar/output work has an O(requirements x blocks)
# term, so bounding CV blocks alone leaves the other axis open. A real rubric is a few dozen lines;
# 400 is roughly 10x an unusually detailed 40-line rubric, while closing the worst-case product at
# 400 x 4000 = 1.6 million. Over-count rubrics fail closed before grammar/prompt construction.
MAX_REQUIREMENTS = 400

# Aggregate decoded payload retained by one batch (R-SEC-2). This admits 25 maximum-size CVs or all
# 500 count-limited CVs at a 100 kB average. The HTTP path serializes decode-to-runner admission;
# with eight running jobs, at most nine such payloads (450 MB) coexist. A drift test pins that
# relationship.
MAX_BATCH_DECODED_BYTES = 50_000_000

# The loopback hosts the browser uses for Host/Origin (INV-1). Settings reuses this exact set for
# bind checks too; ::1 is deliberately unsupported (it was accepted-then-bricked — see the note in
# bootstrap/settings.py).
LOOPBACK_HOSTS = ("localhost", "127.0.0.1")
