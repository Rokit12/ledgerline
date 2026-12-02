#!/usr/bin/env bash
# Run Ledgerline's ledger on Meko Postgres (AMP) from YOUR machine.
#
#   cp .env.example .env    # add MEKO_API_KEY (and ANTHROPIC_API_KEY for model summaries)
#   bash scripts/amp_live.sh
#
# Creates the "household-ledger" cluster in the ledgerline-household datapack with a
# 250m writer whose public endpoint accepts only this machine's IP, then runs every
# session and the 5 what-ifs. Each what-if forks main, gets its own 250m endpoint,
# runs its SQL and is deleted. Peak use: 0.5 vCPU of the Standard tier's 2.
# The cloud_admin password is shown once by Meko and saved to $DATA_DIR/amp-household-ledger.json (mode 600).
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f .env ] && { set -a; . ./.env; set +a; }
: "${MEKO_API_KEY:?set MEKO_API_KEY in .env}"
IP=$(curl -fsS https://api.ipify.org)
export MEKO_MODE=cloud MEKO_AMP=1 MEKO_AMP_CPU=${MEKO_AMP_CPU:-250m} MEKO_AMP_CIDRS="${MEKO_AMP_CIDRS:-$IP/32}"
export DATA_DIR=${DATA_DIR:-data-amp} PYTHONPATH=.
echo "Meko Postgres endpoint will accept only ${MEKO_AMP_CIDRS}"
mkdir -p docs/live
python -u -m ledgerline.headless 2>&1 | sed -u 's/mko_tkn_[A-Za-z0-9]*/***/g' | tee docs/live/amp-live.log
