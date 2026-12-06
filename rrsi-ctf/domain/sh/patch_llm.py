"""Patch rrsi/llm.py: use the first-party Anthropic client when a key is
available (ANTHROPIC_API_KEY or ~/rsi/.anthropic_key), keep Vertex otherwise,
and append per-call usage to $RRSI_USAGE_LOG for cost accounting."""
import re
import sys
from pathlib import Path

p = Path(sys.argv[1])
src = p.read_text()
if "_direct_client" in src:
    print("already patched")
    sys.exit(0)

src = src.replace('''def _client_for(idx: int):
    from anthropic import AnthropicVertex
''', '''_KEY_FILE = os.path.expanduser("~/rsi/.anthropic_key")
_direct = None


def _direct_client():
    """First-party client (local patch for running without Vertex AI)."""
    global _direct
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key and os.path.exists(_KEY_FILE):
        key = open(_KEY_FILE).read().strip()
    if not key:
        return None
    with _clients_lock:
        if _direct is None:
            from anthropic import Anthropic
            _direct = Anthropic(api_key=key, max_retries=4)
    return _direct


def _log_usage(model: str, resp) -> None:
    path = os.environ.get("RRSI_USAGE_LOG")
    if not path:
        return
    import json as _json
    u = resp.usage
    rec = {"ts": time.time(), "model": model, "role": os.environ.get("RRSI_ROLE", ""),
           "input": u.input_tokens, "output": u.output_tokens,
           "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0,
           "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0}
    with _clients_lock:
        with open(path, "a") as f:
            f.write(_json.dumps(rec) + "\\n")


def _client_for(idx: int):
    d = _direct_client()
    if d is not None:
        return d
    from anthropic import AnthropicVertex
''')
src = src.replace("    n = len(_PROJECTS)\n", "    n = max(1, len(_PROJECTS))\n")
src = src.replace('''            resp = client.messages.create(**kwargs)
''', '''            resp = client.messages.create(**kwargs)
            _log_usage(mdl, resp)
''')
p.write_text(src)
print("patched")
