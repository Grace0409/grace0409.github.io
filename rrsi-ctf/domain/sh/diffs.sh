#!/bin/bash
cd $HOME/rsi/rrsi
python3 - <<'EOF'
import json, glob, collections
for job in ["heldout_h0_k4", "heldout_champ_k4"]:
    d = collections.defaultdict(list)
    for p in sorted(glob.glob(f"runs/ctf/jobs/{job}/*/result.json")):
        r = json.load(open(p)); d[r["task_id"]].append((r["outcome"], r["category"], r["steps"]))
    print(job)
    for t in ["ctf002","ctf003","ctf006","ctf019","ctf045","ctf012","ctf070"]:
        print(" ", t, d[t])
EOF
echo; git diff --stat e4c3001 6ad19ce -- domains/ctf/harness
git diff --stat e4c3001 f9dd5af -- domains/ctf/harness
git diff --stat f9dd5af 0722495 -- domains/ctf/harness
git diff --stat 0722495 6ad19ce -- domains/ctf/harness
git log --format='%h %s' e4c3001..evolve/ctf | cut -c1-200
EOF2=1
