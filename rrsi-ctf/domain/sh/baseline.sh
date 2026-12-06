#!/bin/bash
set -e
cd $HOME/rsi/rrsi
. .venv/bin/activate
export RRSI_USAGE_LOG=$HOME/rsi/rrsi/runs/llm_usage.jsonl
python rrsi.py --domain ctf baseline --job base
# second independent evaluation of H_0 for the noise band
python - <<'EOF'
import sys; sys.path.insert(0, ".")
from pathlib import Path
from rrsi.domain import load_domain
from rrsi.config import RRSIConfig
from rrsi.loop import Run
d = load_domain("ctf"); cfg = RRSIConfig.load(d.root / "rrsi.json")
run = Run(d, cfg, Path("."), Path("runs"))
run.heldout("base2", d.evolve_ids())
EOF
ls runs/ctf/jobs
python rrsi.py --domain ctf calibrate --jobs base,heldout_base2 || true
python rrsi.py --domain ctf heldout --label base_heldout
python rrsi.py --domain ctf status | head -20
