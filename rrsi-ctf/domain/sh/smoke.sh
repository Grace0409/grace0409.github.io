#!/bin/bash
set -e
cd $HOME/rsi/rrsi
. .venv/bin/activate
export RRSI_USAGE_LOG=$HOME/rsi/rrsi/runs/llm_usage.jsonl
mkdir -p runs
python - <<'EOF'
import sys; sys.path.insert(0, ".")
from rrsi.llm import generate
print("opus:", generate("Reply with exactly: OK", model="claude-opus-5-5", max_tokens=64))
EOF
python rrsi.py --domain ctf smoke
cat runs/ctf/jobs/smoke/*/result.json | python -c "import sys,json; [print(l) for l in sys.stdin]" | grep -E '"(task_id|outcome|steps|tokens|seconds)"'
