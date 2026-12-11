# Ledgerline: the planner that remembers

**Theme 5 · Financial planning.** A synthetic household meets the planner four times over six months. Budget, debt, savings and goals agents share one picture kept in Meko memory (`ledgerline-household`). The knowledge base holds the planning rules, the household budget and a synthetic bank statement the household shares at each session. Every session is also stored as a Meko conversation (`ledgerline-conversations`) in the household's own words. Each session's plan is an artifact. *For education and demonstration only. Not financial advice. Synthetic data only.*

**Key tools:** **ofxparse** (imports bank statement files) · **numpy-financial** (loan payoff maths) · **Meko Postgres branches** (each what-if gets its own copy of the ledger; branch creation tested on hosted Meko).

**Live demo:** [rokit12.github.io/ledgerline/](https://rokit12.github.io/ledgerline/). It's a recorded run on hosted Meko with Claude: click the numbered steps to replay what the agents did, and open any item to see its Meko decision trace. To run it live, follow [Setup](#setup).

## Contents

1. [Overview](#overview)
2. [Architecture](#architecture)
3. [Results](#results-offline-local-meko-stand-in)
4. [Retrieval quality and Meko self-learning](#retrieval-quality-and-meko-self-learning)
5. [Live with Claude on hosted Meko](#live-with-claude-on-hosted-meko)
6. [Demo video](#demo-video)
7. [Run](#run)
8. [Setup](#setup)
9. [Bank files and loan maths](#bank-files-and-loan-maths)
10. [How it's built](#how-its-built)
11. [Models](#models)
12. [What running on hosted Meko taught us](#what-running-on-hosted-meko-taught-us)
13. [Meko plan limits](#meko-plan-limits)
14. [Notes](#notes)

## Overview

![Ledgerline](docs/screenshots/ledgerline.png)

| Session | What happens |
|---|---|
| 1 · First meeting | intake saves income, spending, debts, goals, risk and preferences as memories; plan v1 |
| 2 · Check-in | nothing re-asked; updated balances update memories in place; plan adjusts |
| 3 · Baby on the way | life event: emergency-fund target 3 → 6 months, childcare budgeted, house date honestly moves, insurance checklist |
| 4 · New job + what-if | income memory updated; card paid off; avalanche moves to the car loan; "house a year earlier?" costed, citing the session-1 conversation where the goal was set |

**Statements and budget.** The household shares last month's statement at each session (`statement_2026-12.md` … `statement_2027-06.md`: transactions plus category totals). It goes into the knowledge base, and the budget agent reads it back through `knowledgebase_search`, compares it with `household_budget.md`, and plans on actual spending instead of the household's estimate. Session 1 flags dining and holiday shopping ($550/month over); by session 4 spending is within budget.

**The ledger is Postgres inside the datapack (Meko AMP).** At each session the intake agent writes the statement's transactions into a `tx` table in a Meko AMP database (`household-ledger`, in the household datapack). The budget agent totals them with SQL and cross-checks the result against the statement header it retrieved from the knowledge base; the trace records the SQL, the database and whether the two agree. Structured money data stays in Postgres, and the facts, decisions and conversations stay in memory.

**What-if engine.** Five scenarios re-run the same agents on a copy of the remembered profile: house a year earlier, an $80,000 down payment, Ingrid between jobs for 6 months (savings cover the shortfall for 5 months), lifestyle cut 15%, daycare at $1,800. The two that change money flows (lifestyle cut, job loss) run on a zero-copy fork of the ledger (`amp_branch_create`). The agents change the fork with SQL, re-plan from it, and delete the branch, so the household's real ledger is never touched (tested). Run them all with the "What-if scenarios" step, or one at a time from a session's buttons; each is its own trace.

## Architecture

```mermaid
flowchart LR
  OFX[Bank statements<br/>OFX via ofxparse] --> IMP[Intake agent]
  IMP --> LED[(Ledger<br/>Meko Postgres / SQLite)]
  IMP -->|facts, goals| HH[(ledgerline-household<br/>memories + planning rules KB)]
  P[Planner, session N] -->|recall| HH
  P -->|recall earlier sessions| CV[(ledgerline-conversations)]
  P --> SUM[Plain-language summary<br/>Claude, amounts checked]
  P --> WI[What-if scenarios]
  WI -->|fork| BR[Postgres branch per what-if<br/>Meko AMP]
  BR -->|delete after| LED
  SL[Meko self-learning] -.->|weak searches → context notes| HH & CV
```

Solid arrows are what agents read and write in Meko; dotted ones are traces and the self-learning loop.

## Results (offline, local Meko stand-in)

| | S1 | S2 | S3 | S4 |
|---|---:|---:|---:|---:|
| Facts recalled from memory | 0 | 15 | 15 | 17 |
| Questions re-asked (Meko) | 0 | **0** | **0** | **0** |
| Questions re-asked (no memory) | 0 | 9 | 9 | 7 |
| Recommendations with traced sources | 100% | 100% | 100% | 100% |
| Lifestyle over budget, from statement ($/mo) | 550 | 240 | 115 | 0 |
| Earlier conversation moments recalled | 0 | 1 | 2 | 3 |

An earlier version (no statements, conversations or scenario engine) was verified on hosted Meko with results identical to offline, and its replays reproduced from the live traces. It ran on one shared datapack (account limit), so datapack separation was checked agent-side only. **Live on hosted Meko, current version** (Standard tier, Nov 28, 2026, [log](docs/live/ledgerline-live-2026-11-28.log)): same as offline for facts recalled (15–17), questions re-asked (0 vs 9 without memory), sourced recommendations (100%) and overspend from the statements ($550 → $0). Earlier planning conversations were recalled in sessions 3 and 4 (2 and 4 moments). Session 2 found none: hosted Meko stores conversation messages with a delay, and in the demo session 2 starts seconds after session 1 (real sessions are weeks apart). The first live attempt recalled nothing at all. That was a real difference from the stand-in, now fixed: `context_search` only searches the current conversation, so recall now lists and reads the datapack's earlier conversations. The ledger ran on local SQLite in this run (Meko Postgres needs `MEKO_AMP=1`, below).

Offline, the AMP database and branches come from the local stand-in, which uses one SQLite file per branch and enforces the Free tier's 0.5 vCPU cap. On hosted Meko, set `MEKO_AMP=1`, `MEKO_AMP_CPU=250m` (main plus one fork fit in 0.5 vCPU) and `MEKO_AMP_CIDRS=<your public IP>/32`. The control plane is verified on hosted Meko (Standard tier, Dec 1, 2026, [log](docs/live/amp-probe.log)): cluster with a 250m writer in 24 s, two what-if forks at 2 s each, fork endpoints in 16 s, cleanup in 8 s per fork. The response shapes are now read exactly as hosted Meko returns them, and the stand-in returns the same shapes. Our build machine cannot open database connections, so the SQL itself has not run on hosted AMP yet: `bash scripts/amp_live.sh` runs the whole thing from your machine, with the endpoint open only to your IP.

Every recommendation lists the memory ids and the planning rule behind it; the plan diff is in each session's trace and artifact.

## Retrieval quality and Meko self-learning

Every repo ships `mekokit/learning.py`, which uses Meko's self-learning tools on the hosted service. It runs in five steps:

1. `selflearning_query_log` lists the agents' searches that Meko rated low or mid.
2. For each one, Claude checks whether any stored memory or knowledge document answers it.
3. If one does, the loop adds a `CONTEXT NOTE` memory that pairs the question with that answer word for word.
4. `selflearning_verify` asks Meko to replay the original search and say whether its score went up.
5. Eight held-out probes (`ledgerline/probes.py`) score retrieval before and after, with hit@1, hit@3 and MRR. If those probes get worse, the loop deletes its own notes.

Run on hosted Meko, 2026-12-04 ([json](docs/live/selflearning-cloud-2026-12-04.json)):

| Probes (held out) | hit@1 | hit@3 | MRR |
|---|---:|---:|---:|
| Before · as agents ask today | 62% | 100% | 0.81 |
| Before · as a plain question | 50% | 100% | 0.75 |
| After loop · as agents ask today | 62% | 100% | 0.81 |
| After loop · as a plain question | 50% | 100% | 0.75 |

| Datapack (Meko's replay of real agent searches) | Weak searches | Note added | Score up | Mean score gain | Band up | Reached high |
|---|---:|---:|---:|---:|---:|---:|
| ledgerline-conversations | 2 | 1 | 1 | +0.06 | 0 | 0 |
| ledgerline-household | 0 | 0 | 0 | – | 0 | 0 |

Only 2 weak searches were logged. One got a note, and its score went up slightly. The held-out probes did not change.

Run it yourself: `MEKO_MODE=cloud python -m mekokit.learning ledgerline`. Use `--seed` for the local stand-in.

## Live with Claude on hosted Meko

Nov 29, 2026: hosted Meko (Standard tier) plus `claude-sonnet-5-5`, every model call real (0 fallbacks), [log](docs/live/ledgerline-live-claude-2026-11-29.log).

Same plan results (questions re-asked 0 against 9 without memory, every recommendation sourced, overspend $550 → $0). The model wrote each session's plain-language summary, and **every dollar amount in them matched the plan (73/73)**. Session 2 now recalls session 1's conversation (2 moments; 0 before the app waited for hosted Meko to finish storing it).

**Dec 1 rerun with OFX and numpy-financial** ([log](docs/live/ledgerline-live-claude-2026-12-01.log)): every OFX statement parsed and categorised (24 transactions each, 0 uncategorised), ledger totals matched the statement header, and the debt agent's payoff maths came through in the plan ("$6,800 card at 22% paid off in 11 months with $768 interest; saves $3,037 in interest against minimum payments only"). Summary dollar amounts matched the plan 73/73; earlier conversations recalled in sessions 2–4 (2, 4, 5 moments).

## Demo video
[docs/demo/ledgerline.mp4](docs/demo/ledgerline.mp4): narrated, captioned walk-through of every step (captions also in [ledgerline.srt](docs/demo/ledgerline.srt)). It is recorded from the dashboard on the local Meko stand-in, so anyone can regenerate it, and ends on the numbers from the live run on hosted Meko with Claude.
```bash
python scripts/demo_video.py          # add --live to record against hosted Meko and the model
```
Narration is in `docs/demo/narration.json`. The voice is Piper (`pip install piper-tts`, set `PIPER_VOICE` to an .onnx voice), or espeak-ng if Piper is not installed. Needs ffmpeg and playwright's Chromium.

Shot list for a longer hand-recorded version:
Session 1 (memory panel fills) → session 2 (zero questions; "recalled 15") → session 3 (open "emergency fund" recommendation: sources + rule; changes list) → session 4 what-if (recalled conversation) → "What-if scenarios" (job loss runway) → baseline row "questions re-asked".

## Run
```bash
uvicorn ledgerline.server:app --port 8005     # or: python -m ledgerline.headless
```

To record a run as a static demo page (this is how the live demo was made):

```bash
MEKO_MODE=cloud python -m mekokit.snapshot ledgerline rules session1 session2 session3 session4 baseline --out demo-site
```

## Setup

```bash
pip install -r requirements.txt
python -m pytest -q                              # no keys needed
uvicorn ledgerline.server:app --port 8005         # dashboard at http://localhost:8005
python -m ledgerline.headless                        # or headless, printing the metrics
```

Open the dashboard, press the numbered steps left to right, then click any item. The timeline shows every agent step (retrievals, memory writes, access denials, tool calls) with timing and tokens. **Replay from Meko trace** re-runs the decision from the trace stored in Meko, and **Raw Meko trace** shows `conversation_get`.

**Connect real Meko.** `cp .env.example .env` and set `MEKO_API_KEY` (from your Meko account → API keys). The app then uses hosted Meko and creates its datapacks on first use. `ANTHROPIC_API_KEY` is optional: with it, agents that write text use Claude and real token usage is recorded. `DATABASE_URL` (YugabyteDB/Postgres, see `docker-compose.yml`) is optional for the app's own tables; SQLite otherwise. On a Free-tier account that can't create more datapacks, map them onto an existing one: `MEKO_DATAPACK_MAP="*=meko_default_datapack"`.

## Bank files and loan maths

**Statements arrive as OFX**, the format banks export ("Download transactions"). The intake agent parses the file with [ofxparse](https://github.com/jseutter/ofxparse) and categorises each transaction by payee (payroll → income, rent and groceries → essentials, named restaurants and shops → lifestyle, loan payments → debt). It then writes the transactions to the ledger, and the OFX file is kept as a Meko artifact of the session. The budget agent's existing check, ledger SQL totals against the statement header in the knowledge base, verifies the whole round trip: all 96 transactions across the four statements land in the right category, and the totals agree.

**Debt payoff uses real loan maths** ([numpy-financial](https://numpy.org/numpy-financial/) `nper`, monthly compounding at the debt's APR). It replaces a balance ÷ payment estimate that ignored interest. For the $4,800 card at 22.9%, the plan now says "paid off in 10 months with $506 interest; saves $2,395 in interest against minimum payments only" (the old estimate said 9 months and gave no interest figure).

## How it's built

```
ledgerline/        the agents, data, app, dashboard server, headless runner, tests
mekokit/       the Meko layer: MCP client, typed Meko client, local stand-in with Meko's tool surface (tests and keyless
               runs), per-agent datapack scopes and roles, decision traces (one Meko conversation per decision),
               knowledge seeding, plain-English explanations, Postgres in the datapack (AMP), token accounting, dashboard
tests/         tests for mekokit
scripts/       screenshots.py: runs the dashboard and captures docs/screenshots/ledgerline.png
```

Offline runs use `mekokit`'s local stand-in, which implements Meko's tool names and the response shapes verified on hosted Meko. Live runs use the same code against `https://mcp.mekodata.ai/mcp` (logs in [docs/live](docs/live)).

## Models

With `ANTHROPIC_API_KEY` set, agents call Claude (`claude-sonnet-5-5` by default; set `LLM_MODEL` to change it). Here the model writes a plain-language summary of each session's plan for the household. What stays deterministic, so results are auditable and replayable: every figure and recommendation (budget, debt, savings and goal agents compute them); the app checks that every dollar amount in the summary appears in the plan.

Without a key, each model call is replaced by deterministic text built from the same retrieved context, and tokens are estimated from the exact prompt. Every run with a key ends with a line like `llm: claude-sonnet-5-5 · 96 model calls · 0 fallbacks`. Any call that failed is counted as a fallback and its error is shown, never hidden. Extended thinking is off for these short, structured turns (`LLM_THINKING=1` turns it on).

## What running on hosted Meko taught us

All of these are handled in `mekokit` and pinned by tests against the local stand-in:

1. **Stored turns become memories.** Meko auto-extracts memories from conversation turns, and memory search spans every agent in a datapack. Traces therefore live in a separate `ledgerline-traces` datapack, and evidence only counts if it carries our metadata `kind`, or comes from one of our agents and *starts with* our header (extracted text can quote headers).
2. **`context_search`'s knowledge bucket came back empty for promoted knowledge**, while `knowledgebase_search` found it; the client falls back automatically and labels it. Hosted KB search also trims results relative to the best match, so agents query per concern.
3. **Document upload never indexed** (S3 upload accepted, document stayed `awaiting_upload`), while `memory_promote` makes content searchable immediately, so knowledge is seeded via promote.
4. **Response shapes differ by tool**: `memory_add` takes metadata as a JSON string; `memory_get_all` returns `memories` / `promoted_memories` with `data` and no metadata; tool results can be JSON text inside `structuredContent`; `conversation_get` returns JSON already parsed.
5. **Eventual consistency**: new conversations can 404 for seconds; new memories take seconds to become searchable. Writes retry with backoff; agents keep a write-through view of their own recent writes.
6. **`memory_delete_all` removes ~1 row per call**, so reset deletes by id in parallel.
7. **`conversation_add_message` is accepted asynchronously**: a trace read right after writing can miss the last messages (an audit read 7 s after billing found 0 of 5 denials; re-read later, 5 of 5). `from_meko` now waits until Meko holds every step that was written.
8. **Each API key is rate-limited.** Eight apps running at once got `PAT_RATE_LIMITED` ("retry after 60s"). The client now waits the time Meko asks for and retries.
9. **`context_search` only searches the current conversation.** Its conversation bucket came back empty for earlier sessions that were stored in the same datapack. Recalling past conversations now lists the datapack's conversations and reads them (`recall_conversations`). Meko does extract memories from those turns automatically, and memory search finds them.
10. **Long write runs meet gateway errors.** Writing about 3,600 customer-memory updates hit a `502 Bad Gateway` once and a dropped connection once. The client now retries those for calls that are safe to repeat (searches, reads, updates), but not for adds, where a retry could create a duplicate.

## Meko plan limits

The live runs of Nov 28, 2026 used the **Standard** tier (50 datapacks, 10,000 conversations, 30,000 memory adds; mekodata.ai/pricing). The notes below are from the Free tier, where development started.


Free accounts can create 10 datapacks **over the account's lifetime** (deleting datapacks does not free slots: measured) and get 1,000 lifetime calls each for `conversation_add_message`, `context_search`, `memory_search` and `knowledgebase_search` (Meko docs). Traces are therefore written as **one Meko message per decision** containing every step (set `MEKO_TRACE_MODE=step` for one message per step). One full live pass of all eight apps needs about 18 datapacks and ~460 trace messages, ~345 `context_search`, ~250 `memory_search` calls. Before recording all eight live, upgrade to Standard or ask Yugabyte (Discord) for hackathon credits; or use `MEKO_DATAPACK_MAP="*=<existing datapack>"` to run apps inside one existing datapack (at the cost of server-side separation and some retrieval quality).

## Notes

- All data is synthetic. Any ground-truth labels are used only for scoring; agents never see them.
- Without an LLM key, agents are deterministic: they build the real prompts, retrieve from Meko and follow its context, but generation is rule- or template-based, and tokens are estimated from the exact prompts. The effect of shared context is measured the same way with or without a model.
- A demonstration only: not financial advice.
