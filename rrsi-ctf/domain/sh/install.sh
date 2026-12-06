#!/bin/bash
# Copy the CTF domain into the RRSI repo, patch llm.py, run unit tests, commit.
set -e
SRC=$(dirname $(readlink -f $0))/..
R=$HOME/rsi/rrsi
D=$R/domains/ctf
mkdir -p $D/data $D/bench $D/harness
cp $SRC/adapter.py $SRC/briefs.py $SRC/SKILL.md $SRC/PATTERNS.md $SRC/rrsi.json $D/
cp $SRC/bench/run_tasks.py $D/bench/
cp $SRC/harness/*.py $D/harness/
cd $R
. .venv/bin/activate
python $SRC/sh/patch_llm.py rrsi/llm.py
grep -q "^runs/" .gitignore || echo "runs/" >> .gitignore
python -m pytest -q tests 2>&1 | tail -2
python - <<'EOF'
import sys; sys.path.insert(0, ".")
from rrsi.domain import load_domain
d = load_domain("ctf")
print("evolve", len(d.evolve_ids()), "heldout", len(d.heldout_ids()), "critic patterns", len(d.critic_patterns))
EOF
git -c user.name=rrsi-ctf -c user.email=rrsi-ctf@localhost add -A domains/ctf rrsi/llm.py .gitignore
git -c user.name=rrsi-ctf -c user.email=rrsi-ctf@localhost commit -qm "ctf domain (InterCode-CTF offline subset) + direct Anthropic client" && git log --oneline -1
