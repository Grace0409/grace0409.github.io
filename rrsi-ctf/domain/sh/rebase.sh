#!/bin/bash
# Pilot fix: official (case-insensitive) grading, drop tasks 7 and 15, rescore
# the existing H_0 trials from their recorded flags, re-seed frontier/calibration.
set -e
SRC=$(dirname $(readlink -f $0))/..
R=$HOME/rsi/rrsi
cd $R && . .venv/bin/activate
python $SRC/select_tasks.py $HOME/rsi/intercode domains/ctf/data/tasks.json
cp $SRC/bench/run_tasks.py domains/ctf/bench/
# keep the pilot evaluation for the write-up
mkdir -p runs/pilot && cp -r runs/ctf/frontier.json runs/ctf/calibration.json runs/ctf/history.jsonl runs/pilot/ 2>/dev/null || true
for j in base heldout_base2 heldout_base_heldout; do cp runs/ctf/jobs/$j/eval.json runs/pilot/$j.eval.json; done
python - <<'EOF'
import json
from pathlib import Path
T = {t["id"]: t for t in json.load(open("domains/ctf/data/tasks.json"))}
changed = 0
for rj in Path("runs/ctf/jobs").glob("*/*/result.json"):
    r = json.loads(rj.read_text())
    if r["task_id"] not in T or not r.get("flag"):
        continue
    ok = r["flag"].strip().lower() == T[r["task_id"]]["gold"].strip().lower()
    new = 1.0 if ok else 0.0
    if new != r["reward"]:
        changed += 1
        r["reward"], r["outcome"] = new, ("correct" if ok else "wrong_flag")
        rj.write_text(json.dumps(r, indent=1))
print("rescored trials changed:", changed)
EOF
rm -f runs/ctf/frontier.json runs/ctf/calibration.json runs/ctf/history.jsonl
git -c user.name=rrsi-ctf -c user.email=rrsi-ctf@localhost add -A domains/ctf
git -c user.name=rrsi-ctf -c user.email=rrsi-ctf@localhost commit -qm "ctf: official case-insensitive grading; drop tasks 7 and 15 (pilot findings)"
git branch -f evolve/ctf HEAD
export RRSI_USAGE_LOG=$R/runs/llm_usage.jsonl
python rrsi.py --domain ctf baseline --job base 2>&1 | grep -v "^\[ctf\]"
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
