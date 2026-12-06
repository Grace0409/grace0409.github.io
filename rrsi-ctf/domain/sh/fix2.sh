#!/bin/bash
set -e
SRC=$(dirname $(readlink -f $0))/..
cd $HOME/rsi/rrsi && . .venv/bin/activate
python $SRC/sh/patch_llm2.py rrsi/llm.py
python - <<'EOF'
import sys, json, os; sys.path.insert(0, ".")
os.environ["RRSI_USAGE_LOG"] = "/tmp/llm_test.jsonl"
from rrsi.llm import generate
print(generate("Reply with exactly: OK", model="claude-opus-5-5", max_tokens=64))
print(open("/tmp/llm_test.jsonl").read().strip().splitlines()[-1])
EOF
git -c user.name=rrsi-ctf -c user.email=rrsi-ctf@localhost commit -qam "llm: server-side refusal fallback for search roles; log served model" && git log --oneline -1
rm -rf runs/ctf/r0
