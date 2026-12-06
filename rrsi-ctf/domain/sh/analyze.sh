#!/bin/bash
set -e
SRC=$(dirname $(readlink -f $0))/..
cd $HOME/rsi/rrsi && . .venv/bin/activate
mkdir -p $SRC/results
python $SRC/analyze.py $HOME/rsi/rrsi $SRC/results
echo "final seconds: $(( $(cat runs/ctf/final.end) - $(cat runs/ctf/final.start) ))"
