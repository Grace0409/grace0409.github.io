#!/bin/bash
set -e
cd $HOME/rsi/rrsi
test -d .venv || uv venv -q -p 3.12 .venv
. .venv/bin/activate
uv pip install -q -e ".[dev]" anthropic 2>&1 | tail -3
python -c "import anthropic; print('anthropic', anthropic.__version__)"
if [ -s $HOME/rsi/.anthropic_key ]; then echo "key: present ($(wc -c < $HOME/rsi/.anthropic_key) bytes)"; else echo "key: missing"; fi
