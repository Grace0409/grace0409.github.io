#!/bin/bash
set -e
SRC=$(dirname $(readlink -f $0))/..
cd $HOME/rsi/rrsi && . .venv/bin/activate
git branch --show-current
cp $SRC/adapter.py domains/ctf/adapter.py
python - <<'EOF'
import sys; sys.path.insert(0, ".")
from rrsi.domain import load_domain
d = load_domain("ctf")
names = [m for p, m in d.critic_patterns if "asset file name" in m]
print(len(names), "asset-name patterns; sample:", names[:6])
print("bare words left:", [m for m in names if not any(c in m.split("'")[1] for c in "._-0123456789")])
EOF
git -c user.name=rrsi-ctf -c user.email=rrsi-ctf@localhost commit -qam "ctf critic: drop bare-word asset names from the denylist (round 0 finding)" && git log --oneline -1
