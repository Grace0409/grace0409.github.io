#!/bin/bash
cd $HOME/rsi/rrsi
echo "main status:"; git status --short | head
echo "evolve tip:"; git log --oneline -1 evolve/ctf
echo "memory diffs write to:"; git diff 6ad19ce 0291796 -- domains/ctf/harness | grep -nE "open\(|Path\(|expanduser|/tmp|STATE|environ" | head
git diff 6ad19ce 68cca1d -- domains/ctf/harness | grep -nE "open\(|Path\(|expanduser|/tmp|STATE|environ" | head
echo "stray memory files:"; find $HOME/rsi /tmp -maxdepth 4 -newer runs/ctf/round_7.start \( -name "*memory*" -o -name "*lesson*" \) 2>/dev/null | grep -v "/wt/\|/jobs/" | head
