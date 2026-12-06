#!/bin/bash
cd $HOME/rsi/rrsi && . .venv/bin/activate
python $(dirname $(readlink -f $0))/fails.py base heldout_base2 heldout_base_heldout
