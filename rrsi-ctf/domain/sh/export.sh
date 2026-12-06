#!/bin/bash
# Build the public source folder for the blog (no key, no gold flags, no trajectories).
set -e
SRC=$(readlink -f $(dirname $(readlink -f $0))/..)
OUT=$(readlink -f $SRC/../ext/blog)/rrsi-ctf
R=$HOME/rsi/rrsi
rm -rf "$OUT"; mkdir -p "$OUT"/{domain,harness_h0,harness_champion,diffs,runs,results,patches}
cd $SRC
cp adapter.py analyze.py briefs.py SKILL.md PATTERNS.md rrsi.json select_tasks.py MISSION_CHECKLIST.md "$OUT/domain/"
cp -r bench sh "$OUT/domain/"
rm -f "$OUT"/domain/sh/traj.sh "$OUT"/domain/sh/gold.sh
cp harness/*.py "$OUT/harness_h0/"
cp results/results.json results/results.md "$OUT/results/"
cp baseline.log baseline45.log rebase.log final.log "$OUT/runs/" 2>/dev/null || true
cd $R
for f in agent.py prompts.py tools.py skills.py; do git show 6ad19ce:domains/ctf/harness/$f > "$OUT/harness_champion/$f"; done
git diff e4c3001 f9dd5af -- domains/ctf/harness > "$OUT/diffs/r0A_e4c3001_f9dd5af.diff"
git diff f9dd5af 0722495 -- domains/ctf/harness > "$OUT/diffs/r2B_f9dd5af_0722495.diff"
git diff 0722495 6ad19ce -- domains/ctf/harness > "$OUT/diffs/r4B_0722495_6ad19ce.diff"
git diff e4c3001 6ad19ce -- domains/ctf/harness > "$OUT/diffs/H0_to_champion.diff"
git log --format='%h %ad %s' --date=iso e4c3001..evolve/ctf > "$OUT/diffs/evolve_branch_log.txt"
UP=$(git rev-list --max-parents=0 HEAD | tail -1)
git log --format='%h %s' $UP..main > "$OUT/patches/main_log.txt"
git diff $UP main -- rrsi/llm.py > "$OUT/patches/llm_py.diff"
cp runs/ctf/history.jsonl runs/ctf/frontier.json runs/ctf/calibration.json "$OUT/runs/"
[ -f runs/ctf/attribution.jsonl ] && cp runs/ctf/attribution.jsonl "$OUT/runs/"
for t in 0 1 2 3 4 5 6 7; do echo "round $t: $(( $(cat runs/ctf/round_$t.end) - $(cat runs/ctf/round_$t.start) )) s"; done > "$OUT/runs/round_seconds.txt"
python3 - "$OUT" <<'EOF'
import json, sys, os
out = sys.argv[1]
ts = json.load(open("domains/ctf/data/tasks.json"))
json.dump([{k: t[k] for k in ("task_id", "category", "split")} for t in ts], open(f"{out}/domain/split.json", "w"), indent=1)
golds = [t["gold"] for t in ts]
bad = []
for dp, _, fs in os.walk(out):
    for f in fs:
        p = os.path.join(dp, f); s = open(p, errors="ignore").read()
        for g in golds:
            if g in s or g[8:20] in s and len(g) > 20: bad.append((p, g[:12]))
        if "sk-ant" in s: bad.append((p, "KEY"))
print("leak check hits:", len(bad), bad[:5])
EOF
du -sh "$OUT"; find "$OUT" -type f | wc -l
