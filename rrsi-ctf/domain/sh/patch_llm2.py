"""Second local patch of rrsi/llm.py: Opus 5.5's cyber safeguards decline some
search-role calls on CTF traces (stop_reason=refusal, category=cyber). Use the
API's server-side refusal fallback (fallbacks="default") on the direct client,
and log which model actually served each call plus the stop reason."""
import sys
from pathlib import Path

p = Path(sys.argv[1])
src = p.read_text()
if "server-side-fallback" in src:
    print("already patched")
    sys.exit(0)
src = src.replace('''            resp = client.messages.create(**kwargs)
            _log_usage(mdl, resp)
''', '''            if client is _direct:
                resp = client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
            else:
                resp = client.messages.create(**kwargs)
            _log_usage(mdl, resp)
''')
src = src.replace('''           "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0}''',
'''           "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0,
           "served_by": getattr(resp, "model", None), "stop_reason": resp.stop_reason,
           "fallback": any(getattr(e, "type", "") == "fallback_message"
                           for e in (getattr(u, "iterations", None) or []))}''')
p.write_text(src)
print("patched")
