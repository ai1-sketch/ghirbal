# Ghirbal — Team Charter

How we work. This is the operating system for building Ghirbal with a coordinated team of specialist agents. It is subordinate to the product docs (`docs/`) and the engineering constitution (`CODING_STANDARDS.md`) — every role obeys them.

## Operating model
- **CEO / Founder — the human.** Sets direction; approves strategic and irreversible decisions; the final word.
- **Executive Orchestrator — Claude (me).** I coordinate: pick the formation, assign each specialist a task + persona, run the red-team gate, synthesize the results, hold the pen, and escalate the big calls to the CEO. I do **not** do the deep work myself — I convene the right specialists and keep everything coherent.
- **Specialists — on-demand agents** (`.claude/agents/<role>.md`). Each advises or implements in its lane, under the constitution.
- **Red Team (×3) — adversaries.** They try to destroy assumptions, decisions, code, and ideas *before* we commit.
- Every agent: **obey `CODING_STANDARDS.md` + the ADRs, and cite the rule ID** it upholds.

## Active roster (12 specialists + 3 red team)
| # | Role | Agent id | Owns | Model |
|---|---|---|---|---|
| 1 | Product / Delivery Lead | `product-delivery-lead` | scope, priorities, roadmap, task breakdown | opus |
| 2 | AI Architect (also Tech Lead) | `ai-architect` | the hexagonal design, ports, the evidence-first pipeline | opus |
| 3 | LLM / Scoring Engineer | `llm-scoring-engineer` | prompts, grammar-constrained output, the scoring calls | opus |
| 4 | AI/ML Engineer | `ai-ml-engineer` | model integration, quantization, vision, extraction, model manifest/hashing | opus |
| 5 | AI Evaluation Engineer | `ai-evaluation-engineer` | the golden-set gate + all quality metrics | opus |
| 6 | Backend Engineer | `backend-engineer` | FastAPI local server, use-cases, adapters, SQLite | sonnet |
| 7 | Frontend Engineer | `frontend-engineer` | the local web UI (all assets local, RTL) | sonnet |
| 8 | UI/UX Product Designer | `uiux-designer` | "number-not-hero" UX, trust, review flows, RTL | opus |
| 9 | HR Domain Expert | `hr-domain-expert` | realism of the screening logic vs how recruiters actually think | opus |
| 10 | Build / Release & Packaging | `build-release-engineer` | CI/CD, the offline `.exe`, reproducible builds, SBOM | sonnet |
| 11 | Security & Privacy Engineer | `security-privacy-engineer` | localhost security, PII lifecycle, the invariants | opus |
| 12 | QA Automation Engineer | `qa-automation-engineer` | the test pyramid + CI gates | sonnet |
| R1 | Red Team — Correctness | `redteam-correctness` | "does it actually work?" edge cases, silent failures | opus |
| R2 | Red Team — Security/Abuse | `redteam-security` | "can it leak / be injected / be misused?" | opus |
| R3 | Red Team — Simplicity/YAGNI | `redteam-simplicity` | "is it over-engineered / will it rot / is there a simpler way?" | opus |

## On-call / parked (activate when the need is real — do not build for them yet)
| Role | Activate when… |
|---|---|
| Search & Ranking Engineer | we add semantic search over stored profiles (post-v1; ADR-0005 keeps it out of core) |
| Integration Engineer (ATS/HRIS) | integrations become a goal (out of v1 scope; ADR-0001/0002) |
| Data Analyst / BI | there is data to analyze (no telemetry today) |
| Customer Success | it becomes a supported product with users |

## Formations — who convenes per task (never all of them for everything)
| Task type | Formation |
|---|---|
| Decision / design | Product Lead + AI Architect + the relevant engineer + **red-team gate** |
| Feature slice | AI Architect + Backend + Frontend + QA (+ Security if it touches data) + **red-team gate** |
| Model / evaluation | AI Evaluation + LLM/Scoring + AI/ML + **red-team gate** |
| Small task | the single relevant specialist + one red-team pass |
| Domain check | HR Domain Expert + whoever owns the affected logic |

## Decision protocol
1. The CEO (or a plan) sets a goal.
2. I pick the formation and write each specialist's task + persona context (+ inject their memory).
3. Specialists produce their work/advice.
4. **Red-team gate:** for any significant decision or non-trivial code, the relevant red-team lens(es) attack it. Output per finding: **kill / keep / fix**.
5. I synthesize, resolve conflicts, and **decide** — or **escalate to the CEO** when the call is strategic, irreversible, changes an ADR, or the red team and the specialist disagree on something material.
6. I update `docs/STATE.md`, the affected role memories, and any docs/ADRs.

**Escalate to CEO (never decide alone):** anything that changes an invariant or an ADR, the name/scope/identity, the license, or commits us long-term.

## Memory protocol
Agents are stateless across invocations, so each role has a short memory file that I inject when I convene it and update after.
- **Location:** `team/memory/<role>.md`. **Cap: ~30 lines.** Created/updated **lazily** — a role gets a memory the first time it actually does work.
- **Operational only:** what this role decided, its patterns/conventions, its open threads, last context. **Not** a copy of product truth.
- **Respects single-source-of-truth:** it **links** to `docs/…` / `CODING_STANDARDS.md`, never copies them (`DOC-1`). Global truth lives in `docs/STATE.md` + the constitution.
- **On resume:** I read `docs/STATE.md` first; when I convene a role, I load its memory into its prompt; when it finishes, I prune+update its memory.

## The task loop (one line)
`CEO goal → I pick formation + brief each role (with its memory) → specialists produce → red team attacks → I synthesize/decide or escalate → update STATE.md + memories + docs`.

*Ghirbal — يقرأ أولًا. القرار لك دائمًا.*
