#!/bin/bash
# Headroom pilots with H_0 on the evolve set, k=1, outside the RRSI run dir.
cd $HOME/rsi/rrsi && . .venv/bin/activate
IDS=$(python -c "import json;print(','.join(t['id'] for t in json.load(open('domains/ctf/data/tasks.json')) if t['split']=='evolve'))")
H=domains/ctf/harness
J=runs/pilot/jobs
RRSI_CTF_MODEL=claude-haiku-4-5 RRSI_CTF_MAX_STEPS=15 python domains/ctf/bench/run_tasks.py --harness $H --jobs-dir $J --job haiku45_s15 --k 1 --ids $IDS --concurrency 8 > runs/pilot/haiku45_s15.log 2>&1 &
RRSI_CTF_MODEL=claude-haiku-5-5 RRSI_CTF_MAX_STEPS=5 python domains/ctf/bench/run_tasks.py --harness $H --jobs-dir $J --job haiku55_s5 --k 1 --ids $IDS --concurrency 8 > runs/pilot/haiku55_s5.log 2>&1 &
wait
for j in haiku45_s15 haiku55_s5; do
python - $J/$j <<'EOF'
import json, sys
from pathlib import Path
from collections import Counter
rs = [json.loads(p.read_text()) for p in Path(sys.argv[1]).glob("*/result.json")]
c = Counter(r["outcome"] for r in rs)
tok = sum(r["tokens"] for r in rs) / len(rs)
print(Path(sys.argv[1]).name, f"pass {c['correct']}/{len(rs)} = {c['correct']/len(rs):.3f}", dict(c),
      f"mean tokens {tok:.0f}", f"in {sum(r['input_tokens'] for r in rs)} cache {sum(r['cache_read_tokens'] for r in rs)} out {sum(r['output_tokens'] for r in rs)}")
EOF
done
