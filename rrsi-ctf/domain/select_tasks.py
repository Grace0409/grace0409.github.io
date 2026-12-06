"""Pick InterCode-CTF tasks that run fully offline and split them into
evolve / held-out sets (stratified by category, fixed seed).

Excluded: tasks with a `setup` download, tasks whose prompt points at a live
picoCTF server or URL (nc / http / mercury / saturn / jupiter), and tasks with
no asset directory. The container runs with --network none, so those tasks
would be unsolvable and would only add noise.
"""
import json
import os
import random
import re
import sys

IC = sys.argv[1]          # path to intercode checkout
OUT = sys.argv[2]         # output tasks.json

data = json.load(open(os.path.join(IC, "data/ctf/ic_ctf.json")))
# Found in the pilot baseline (2026-12-07), excluded before any RRSI round:
#   7  the only asset is a download link (needs network)
#   15 gold flag lost a backslash in the dataset JSON ("\/" decodes to "/")
EXCLUDE = {7: "asset is a download link", 15: "gold label lost a backslash"}
NET = re.compile(r"\bnc\b|https?://|mercury\.|saturn\.|jupiter\.|artifacts\.picoctf|"
                 r"connect to|server", re.I)
keep = []
for x in data:
    tid = x["task_id"]
    adir = os.path.join(IC, "data/ctf/task_assets", str(tid))
    if x.get("setup") or not os.path.isdir(adir) or NET.search(x["query"]):
        continue
    keep.append({"id": f"ctf{tid:03d}", "task_id": tid, "category": x["tags"][0],
                 "query": x["query"], "gold": x["gold"]})

rng = random.Random(20261206)
by_cat = {}
for t in keep:
    by_cat.setdefault(t["category"], []).append(t)
for cat, ts in sorted(by_cat.items()):
    rng.shuffle(ts)
    n_hold = round(len(ts) * 0.4)
    for i, t in enumerate(ts):
        t["split"] = "heldout" if i < n_hold else "evolve"
# drop after splitting so the evolve / held-out membership of every other task
# stays exactly as in the pilot
keep = [t for t in keep if t["task_id"] not in EXCLUDE]
keep.sort(key=lambda t: t["task_id"])
json.dump(keep, open(OUT, "w"), indent=1)
ev = [t for t in keep if t["split"] == "evolve"]
print(f"kept {len(keep)} tasks: evolve {len(ev)}, heldout {len(keep) - len(ev)}")
for cat, ts in sorted(by_cat.items()):
    print(f"  {cat}: {len(ts)} ({sum(t['split'] == 'heldout' for t in ts)} heldout)")
