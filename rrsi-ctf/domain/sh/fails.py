"""Per-task outcome table across jobs: which tasks fail, how, how often."""
import json
import sys
from collections import defaultdict
from pathlib import Path

jobs = sys.argv[1:]
root = Path.home() / "rsi/rrsi/runs/ctf/jobs"
tasks = {t["id"]: t for t in json.load(open(Path.home() / "rsi/rrsi/domains/ctf/data/tasks.json"))}
tab = defaultdict(list)
for j in jobs:
    for rj in sorted((root / j).glob("*/result.json")):
        r = json.loads(rj.read_text())
        tab[r["task_id"]].append((j, r["outcome"], r["steps"], r["flag"]))
for tid, rows in sorted(tab.items()):
    bad = [x for x in rows if x[1] != "correct"]
    if bad:
        t = tasks[tid]
        print(f"{tid} [{t['category'][:8]}] {t['split']} fails {len(bad)}/{len(rows)} :: {t['query'][:70]!r}")
        for j, o, s, f in bad:
            print(f"     {j:14s} {o:13s} steps={s:2d} flag={str(f)[:50]!r}")
