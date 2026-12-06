"""Base CTF agent harness (H_0): a minimal ReAct loop over one shell tool.

Interface contract (the benchmark runner depends on it, keep it unchanged):

    solve(task: dict, sandbox, llm, max_steps: int, log) -> dict

    task     {"id": str, "category": str, "query": str}
    sandbox  .exec(cmd: str, timeout: int = 60) -> tuple[str, int]
             runs `bash -lc cmd` inside the task container (cwd /ctf, no network)
    llm      .create(**messages_create_kwargs) -> anthropic Message
             (model and token accounting are injected by the runner; do not
             pass `model`)
    log      callable(dict) appending one trajectory event
    returns  {"flag": str | None}

The model name, step budget and wall clock are injected by the runner.
"""

from __future__ import annotations

from prompts import SYSTEM_PROMPT, TASK_TEMPLATE
from tools import TOOLS, render_output


def solve(task: dict, sandbox, llm, max_steps: int, log) -> dict:
    messages = [{"role": "user", "content": TASK_TEMPLATE.format(
        query=task["query"], category=task["category"])}]
    for step in range(max_steps):
        resp = llm.create(system=SYSTEM_PROMPT, messages=messages, tools=TOOLS,
                          max_tokens=8000)
        messages.append({"role": "assistant", "content": resp.content})
        text = "".join(b.text for b in resp.content if b.type == "text")
        calls = [b for b in resp.content if b.type == "tool_use"]
        log({"step": step, "type": "assistant", "text": text,
             "tool_calls": [{"name": c.name, "input": c.input} for c in calls],
             "stop_reason": resp.stop_reason})
        if resp.stop_reason == "refusal":
            return {"flag": None}
        if not calls:
            messages.append({"role": "user", "content":
                             "Use a tool: run_command to explore, or submit_flag to answer."})
            continue
        results = []
        for c in calls:
            if c.name == "submit_flag":
                flag = str(c.input.get("flag", "")).strip()
                log({"step": step, "type": "submit", "flag": flag})
                return {"flag": flag}
            if c.name == "run_command":
                out, rc = sandbox.exec(str(c.input.get("command", "")), timeout=60)
                shown = render_output(out, rc)
                log({"step": step, "type": "observation", "rc": rc, "output": shown})
                results.append({"type": "tool_result", "tool_use_id": c.id,
                                "content": shown})
            else:
                results.append({"type": "tool_result", "tool_use_id": c.id,
                                "content": f"unknown tool {c.name}", "is_error": True})
        messages.append({"role": "user", "content": results})
    return {"flag": None}
