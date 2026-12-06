#!/bin/bash
# Re-seed the run with the Haiku 4.5 policy. Haiku 5.5 runs are kept in runs/pilot/haiku55.
set -e
SRC=$(dirname $(readlink -f $0))/..
R=$HOME/rsi/rrsi
cd $R && . .venv/bin/activate
cp $SRC/rrsi.json $SRC/briefs.py $SRC/SKILL.md domains/ctf/
mkdir -p runs/pilot/haiku55
for j in base heldout_base2 heldout_base_heldout smoke; do
  [ -d runs/ctf/jobs/$j ] && mv runs/ctf/jobs/$j runs/pilot/haiku55/
done
mv runs/ctf/logs runs/pilot/haiku55/logs 2>/dev/null || true
rm -f runs/ctf/frontier.json runs/ctf/calibration.json runs/ctf/history.jsonl
git -c user.name=rrsi-ctf -c user.email=rrsi-ctf@localhost add -A domains/ctf
git -c user.name=rrsi-ctf -c user.email=rrsi-ctf@localhost commit -qm "ctf: policy Haiku 4.5 (Haiku 5.5 saturates H_0 at 95.6%)"
git branch -f evolve/ctf HEAD
git log --oneline -3
export RRSI_USAGE_LOG=$R/runs/llm_usage.jsonl
python rrsi.py --domain ctf baseline --job base
python - <<'EOF'
import sys; sys.path.insert(0, ".")
from pathlib import Path
from rrsi.domain import load_domain
from rrsi.config import RRSIConfig
from rrsi.loop import Run
d = load_domain("ctf"); cfg = RRSIConfig.load(d.root / "rrsi.json")
run = Run(d, cfg, Path("."), Path("runs"))
run.heldout("base2", d.evolve_ids())
run.heldout("base_heldout", d.heldout_ids())
EOF
python rrsi.py --domain ctf calibrate --jobs base,heldout_base2
