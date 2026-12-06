#!/bin/bash
# Final evaluation, fixed before the loop ended (checklist 01:31):
#   held-out x k=4 for H0 (e4c3001) and the champion (tip of evolve/ctf),
#   plus a fresh evolve x k=2 re-measure of the champion (winner's-curse check).
set -e
SRC=$(dirname $(readlink -f $0))/..
cd $HOME/rsi/rrsi && . .venv/bin/activate
export RRSI_USAGE_LOG=$HOME/rsi/rrsi/runs/llm_usage.jsonl
git log --oneline -1 evolve/ctf
date +%s > runs/ctf/final.start
python - <<'EOF'
import sys; sys.path.insert(0, ".")
from pathlib import Path
from rrsi.domain import load_domain
from rrsi.config import RRSIConfig
from rrsi.loop import Run
d = load_domain("ctf"); cfg = RRSIConfig.load(d.root / "rrsi.json")
run = Run(d, cfg, Path("."), Path("runs"))
run.heldout("h0_k4", d.heldout_ids(), ref="e4c3001", k=4)
run.heldout("champ_k4", d.heldout_ids(), ref="evolve/ctf", k=4)
run.heldout("champ_evolve_k2", d.evolve_ids(), ref="evolve/ctf", k=2)
EOF
date +%s > runs/ctf/final.end
mkdir -p $SRC/results
python $SRC/analyze.py $HOME/rsi/rrsi $SRC/results
