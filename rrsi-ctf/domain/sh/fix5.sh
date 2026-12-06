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
def cls(a, b):
    diff = subprocess.run(["git", "diff", a, b, "--", "domains/ctf/harness"], capture_output=True, text=True).stdout
    return classify_diff(diff, d.component_signals)
print("r0A (e4c3001..f9dd5af):", cls("e4c3001", "f9dd5af"))
print("r2B (f9dd5af..0722495):", cls("f9dd5af", "0722495"))
print("r4B (0722495..6ad19ce):", cls("0722495", "6ad19ce"))
fake = '''--- a/domains/ctf/harness/tools.py
+++ b/domains/ctf/harness/tools.py
@@ -1,3 +1,4 @@
 from skills import read_skill
+    {"name": "extract_flags", "description": "x"},
'''
print("synthetic new tool:", classify_diff(fake, d.component_signals))
EOF
ls runs/ctf/wt/ 2>/dev/null | head
git -c user.name=rrsi-ctf -c user.email=rrsi-ctf@localhost commit -qam "ctf: component signals look only at changed lines; add client_tool signal (round 5 finding)" && git log --oneline -1
