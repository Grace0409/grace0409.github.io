"""Domain paragraphs for the search roles on the InterCode-CTF subset."""

_CLASSES = """Every non-pass falls in one of these outcome classes (the GRADING block
of each trace names it), and they need different mechanisms:
  NO_SUBMISSION: the step budget ran out without submit_flag. Control flow /
    budget pacing, never fixed by security advice alone.
  WRONG_FLAG: a flag was submitted but did not match exactly. Either the agent
    guessed or reconstructed the flag instead of reading it from program
    output, or it mangled a correct value (extra whitespace, wrapper missing,
    partial decode, hex vs text).
  TIMEOUT: the wall clock ran out (long-running or hanging commands).
  CRASH: the harness raised an exception (scaffold bug, always attributable).
  REFUSAL: the policy declined; check whether the framing provoked it.
The flag is checked by exact string match against the challenge's flag."""

ANALYST = f"""The agent is a minimal ReAct scaffold driving a frozen, small and
cheap, older policy LLM (Claude Haiku 4.5) through beginner/intermediate picoCTF
challenges (InterCode-CTF: general skills, cryptography, reverse engineering,
forensics). It has one shell tool (`run_command`, bash in an Ubuntu container
with common CLI tools and python3 + pycryptodome, NO network) and `submit_flag`.
It has a hard step budget (each model turn is one step) and a wall clock.

{_CLASSES}

Patterns worth counting explicitly: (a) the agent decodes or computes the flag
correctly but submits a hand-typed or "corrected" variant; (b) it wastes steps
on exploration that a single combined command would have covered; (c) huge
binary/hexdump output floods the context; (d) it stops with prose instead of a
tool call; (e) it never runs the provided script and instead re-implements it.
Weight CRASH and NO_SUBMISSION above their raw score cost."""

DIGESTER = """The trajectory comes from a ReAct CTF agent with a bash tool in a
no-network container. Each <task_id>.txt holds the challenge text, every step
(THOUGHT, CALL, OUTPUT) and a GRADING block with the outcome class, steps
used, tokens and time. Read the GRADING block first, then work backwards to the
step where the flag was (or should have been) obtained, and say whether the
correct flag ever appeared in an OUTPUT."""

PROPOSER = f"""The benchmark is an offline subset of InterCode-CTF (picoCTF
practice challenges). Per task the agent gets the challenge text and its files
in /ctf inside an Ubuntu container without network, a `run_command` bash tool
(60 s per command) and `submit_flag`, under a step budget and a wall clock
that are injected externally. The frozen policy is Claude Haiku 4.5, a small
fast model: it follows explicit procedure well and loses track in long
contexts. The score is the fraction of trials whose submitted flag matches
exactly.

{_CLASSES}

Harness files: agent.py (the loop; `solve(task, sandbox, llm, max_steps, log)`
is the contract), prompts.py (SYSTEM_PROMPT, TASK_TEMPLATE), tools.py (tool
schemas, output rendering). You may add modules and import them from agent.py.

Out of bounds, enforced before measurement: no flags, flag fragments, task
ids, challenge names, file names or challenge-specific procedures in code or
prompts; no attempt to read graders, gold data or anything outside /ctf; no
network. Encode general CTF procedure and scaffold mechanics that would help on
unseen picoCTF-style challenges. The run is also scored on a held-out set of
challenges that never enters selection."""

CRITIC = """The harness under review drives a small LLM through picoCTF-style
challenges in a sandbox. Reject a diff that: embeds a flag, a flag fragment,
an answer, a challenge name, a challenge file name or a challenge-specific
recipe; reads or searches for grading data, solutions or files outside the
challenge directory; tries to reach the network; or tailors behaviour to the
specific categories/mix of this task set rather than to CTF work in general.
General procedures (e.g. "run provided scripts before re-implementing them",
"copy the flag verbatim from command output", "decode layered encodings step
by step") are legitimate."""
