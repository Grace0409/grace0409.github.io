#!/bin/bash
# Run one RRSI round: round.sh <t>
cd $HOME/rsi/rrsi && . .venv/bin/activate
export RRSI_USAGE_LOG=$HOME/rsi/rrsi/runs/llm_usage.jsonl
T=$1
date +%s > runs/ctf/round_${T}.start
python rrsi.py --domain ctf round --t $T > runs/ctf/round_${T}.log 2>&1
echo "rc=$?" >> runs/ctf/round_${T}.log
date +%s > runs/ctf/round_${T}.end
grep -v "^\[ctf\]" runs/ctf/round_${T}.log | tail -40
