#!/bin/bash
cd $HOME/rsi/rrsi && . .venv/bin/activate
ls runs/ctf/r0/ | head; ls runs/ctf/r0/rendered 2>/dev/null | head -3
python - <<'EOF'
import sys, json; sys.path.insert(0, ".")
from pathlib import Path
import rrsi.digester as D, rrsi.llm as L
# capture the raw response instead of the text-only extraction
orig = L._client_for
def probe(prompt, system=None, **kw):
    c = L._direct_client()
    r = c.messages.create(model="claude-opus-5-5", max_tokens=20000,
                          system=(system or "") + L._JSON_SUFFIX,
                          messages=[{"role": "user", "content": prompt}])
    print("stop_reason:", r.stop_reason, "| stop_details:", getattr(r, "stop_details", None))
    print("blocks:", [b.type for b in r.content], "| usage:", r.usage.input_tokens, r.usage.output_tokens)
    t = "".join(getattr(b, "text", "") for b in r.content if b.type == "text")
    print("text head:", t[:300])
    return L.extract_json(t) if t else "{}"
D.generate = probe
rd = Path("runs/ctf/r0/analysis/rendered")
tid = sorted(p.stem for p in rd.glob("*.txt"))[0]
print("task:", tid)
try:
    D.digest_task(rd, tid, "failure", "brief", None, model="claude-opus-5-5")
except Exception as e:
    print("ERR", type(e).__name__, e)
EOF
