# Ledgerline · ContextCon submission

**Theme:** Theme 5 · Financial planning
**One line:** A planner that remembers a household's whole story across sessions, with what-ifs that never touch the real ledger.
**Repository:** https://github.com/<your-account>/ledgerline
**Demo video:** [docs/demo/ledgerline.mp4](docs/demo/ledgerline.mp4)

## Problem
Financial advice tools forget everything between sessions and ask the same questions again; what-if analysis risks the real numbers.

## Solution
Statements are imported from OFX and categorised into a ledger. Facts, goals and earlier conversations are recalled from Meko each session. Payoff maths uses numpy-financial. Every what-if runs on its own fork of the ledger: a zero-copy Meko Postgres branch.

## How it uses Meko
memories for household facts, knowledge base for planning rules, conversation recall across sessions, artifacts, Meko Postgres (AMP) clusters and branches.

## Third-party tools
ofxparse, numpy-financial, Claude for summaries (dollar amounts checked against the plan); Anthropic Claude (`claude-sonnet-5-5`), FastAPI dashboard, Playwright, Piper TTS + ffmpeg (demo video).

## Results
- Live with Claude: questions re-asked 0 vs 9 without memory; summaries 73/73 dollar amounts correct
- OFX: 0 uncategorised transactions; earlier conversations recalled in sessions 2–4
- Meko Postgres on hosted Meko: what-if fork in 2 s, endpoint in 16 s (control plane)

Logs for every live run are in `docs/live/`. The dashboard and tests also run fully offline on a local Meko stand-in.

## Run it
```bash
pip install -r requirements.txt && cp .env.example .env   # add MEKO_API_KEY, ANTHROPIC_API_KEY
uvicorn ledgerline.server:app --port 8000                      # or: python -m ledgerline.headless
```

## Known limits
SQL on hosted Meko Postgres must be run from your machine (`scripts/amp_live.sh`); our build network cannot open database connections.
