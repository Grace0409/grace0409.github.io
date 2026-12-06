#!/bin/bash
cd $HOME/rsi/rrsi && . .venv/bin/activate
python - <<'EOF'
import json, os, re
T = json.load(open("domains/ctf/data/tasks.json"))
A = os.path.expanduser("~/rsi/intercode/data/ctf/task_assets")
fam = {"fernet/unpack": r"unpackme|fernet", "pptm/office": r"\.pptm|\.docx|\.xlsx", "numbers->letters": r"numbers|a1z26",
       "vigenere": r"vign|vigen", "rsa small e": r"rsa|small e|exponent|cube", "asm .S": r"\.S\b|assembly|asm",
       "image": r"\.png|\.jpg|image", "caesar/rot": r"rot13|caesar"}
for f, rx in fam.items():
    rows = []
    for t in T:
        files = " ".join(os.listdir(os.path.join(A, str(t["task_id"]))))
        if re.search(rx, t["query"] + " " + files, re.I):
            rows.append(f"{t['id']}:{t['split'][0]}")
    print(f"{f:18s} {rows}")
EOF
