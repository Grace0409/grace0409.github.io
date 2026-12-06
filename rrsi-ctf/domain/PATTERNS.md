# Patterns (proposer reference)

General scaffold patterns that tend to transfer on agentic CTF work. They are
starting points, not prescriptions; the trajectories decide.

- Verbatim flag handling: the flag should be copied from command output, not
  re-typed. A host-side extractor (regex for `\w+\{[^}]*\}`) over recent outputs
  turns a re-typing error into a lookup.
- Budget awareness: tell the policy how many steps remain when the budget is
  low, and force a best-effort submission on the last step instead of ending
  with nothing.
- No-tool turns: a turn without a tool call wastes a step; re-prompt with the
  exact expected action.
- Output hygiene: long binary or hexdump output buries the useful lines; keep
  head and tail, or summarize counts, rather than cutting only the tail.
- Batching: one command that chains several inspections (file, ls -la, head)
  saves steps for a small model.
- Run-before-reimplement: when a challenge ships a script, running it (or
  patching it minimally) is usually cheaper than reimplementing its logic.
- Layered encodings: decode step by step and print each intermediate result.
