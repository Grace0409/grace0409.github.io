#!/bin/bash
set -e
SRC=$(dirname $(readlink -f $0))/..
cd $HOME/rsi/rrsi && . .venv/bin/activate
cp $SRC/adapter.py domains/ctf/adapter.py
python - <<'EOF'
import sys, subprocess; sys.path.insert(0, ".")
from rrsi.domain import load_domain
from rrsi.components import classify_diff
d = load_domain("ctf")
diff = subprocess.run(["git", "diff", "f9dd5af", "0722495", "--", "domains/ctf/harness"], capture_output=True, text=True).stdout
print("r2B diff now classified as:", classify_diff(diff, d.component_signals))
EOF
git -c user.name=rrsi-ctf -c user.email=rrsi-ctf@localhost commit -qam "ctf: component signals check structural components first (round 3 finding)" && git log --oneline -1
