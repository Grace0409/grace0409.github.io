#!/bin/bash
# review.sh <commit>  : diff vs parent, leak grep, search-role usage and cost so far
cd $HOME/rsi/rrsi && . .venv/bin/activate
C=$1
echo "=== diff $C ==="
git diff $C~1 $C --stat
git diff $C~1 $C -- domains/ctf/harness | head -${2:-400}
echo "=== leak grep on accepted harness (flags, gold substrings, task ids) ==="
python - $C <<'EOF'
import json, subprocess, sys, re
c = sys.argv[1]
files = subprocess.run(["git", "ls-tree", "-r", "--name-only", c, "domains/ctf/harness"], capture_output=True, text=True).stdout.split()
src = "\n".join(subprocess.run(["git", "show", f"{c}:{f}"], capture_output=True, text=True).stdout for f in files)
T = json.load(open("domains/ctf/data/tasks.json"))
hits = []
for t in T:
    inner = t["gold"].split("{", 1)[-1].rstrip("}")
    for frag in {inner, inner[:12]}:
        if len(frag) >= 6 and frag.lower() in src.lower():
            hits.append((t["id"], frag))
    if t["id"] in src:
        hits.append((t["id"], "task id"))
print("gold/id hits:", hits or "none")
print("picoCTF{ literal occurrences:", re.findall(r"picoCTF\{[^}]{0,30}\}?", src))
EOF
echo "=== search-role usage ==="
python - <<'EOF'
import json
P = {"claude-opus-5-5": (4, 20, 0.2), "claude-sonnet-5-5": (2, 10, 0.1), "claude-opus-5": (5, 25, 0.5), "claude-opus-4-8": (5, 25, 0.5), "claude-sonnet-5": (2, 10, 0.2)}
rows = [json.loads(l) for l in open("runs/llm_usage.jsonl")]
from collections import Counter, defaultdict
agg = defaultdict(lambda: [0, 0, 0, 0, 0])
for r in rows:
    m = r.get("served_by") or r["model"]
    a = agg[m]; a[0] += 1; a[1] += r["input"] + r.get("cache_write", 0); a[2] += r["output"]; a[3] += r.get("cache_read", 0); a[4] += 1 if r.get("fallback") else 0
tot = 0
for m, (n, i, o, cr, fb) in agg.items():
    pi, po, pc = P.get(m, (4, 20, 0.2))
    cost = i / 1e6 * pi + o / 1e6 * po + cr / 1e6 * pc
    tot += cost
    print(f"{m}: calls {n}, in {i}, out {o}, cache_read {cr}, fallback_calls {fb}, ~${cost:.2f}")
print(Counter(r.get("stop_reason") for r in rows))
print(f"search total ~${tot:.2f}")
EOF
echo "=== policy tokens per job ==="
python - <<'EOF'
import json
from pathlib import Path
for jd in sorted(Path("runs/ctf/jobs").iterdir()):
    rs = [json.loads(p.read_text()) for p in jd.glob("*/result.json")]
    if not rs: continue
    i = sum(r["input_tokens"] for r in rs); o = sum(r["output_tokens"] for r in rs)
    print(f"{jd.name:24s} trials {len(rs):3d} pass {sum(r['reward'] for r in rs):5.0f} in {i:9d} out {o:7d} ~${i/1e6*1+o/1e6*5:.2f}")
EOF
