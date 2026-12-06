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

import re

from prompts import SYSTEM_PROMPT, TASK_TEMPLATE
from tools import TOOLS, render_output

try:
    from skills import injected_text, read_skill
except Exception:  # never let the skill module break the loop
    def injected_text(category, query):
        return ""

    def read_skill(name):
        return "Skills unavailable."

try:
    from skills import select_skills, observed_skills, SKILLS as _SKILLS
except Exception:  # observation-triggered skills are optional
    def select_skills(category, query, limit=2):
        return []

    def observed_skills(output, rc, shown):
        return []

    _SKILLS = {}


def _observed_skill_note(out, rc, shown_skills) -> str:
    """At most one not-yet-shown skill whose trigger matches this raw output."""
    try:
        names = observed_skills(out, rc, shown_skills)
        for n in names:
            if n in _SKILLS:
                shown_skills.add(n)
                return ("\n[harness] This output matches a known artifact class; procedure:\n"
                        + _SKILLS[n])
    except Exception:
        return ""
    return ""

# Flag-shaped text: a prefix mentioning ctf/flag/pico followed by a braced body.
_OPEN, _CLOSE = chr(123), chr(125)
FLAG_RE = re.compile(r"\b[A-Za-z0-9_]*(?:ctf|flag|pico)[A-Za-z0-9_]*\x7b[^\x7b\x7d\n]+?\x7d", re.I)


def _flag_candidates(text) -> list:
    """Extract plausible flag candidates verbatim from tool output."""
    found = []
    try:
        for m in FLAG_RE.finditer(text or ""):
            s = m.group(0)
            inner = s[s.index(_OPEN) + 1:-1]
            if not inner or inner.strip() != inner or len(inner) > 200:
                continue
            if any(ch in inner for ch in "\"'`$\\") or " + " in inner or "%s" in inner:
                continue
            # Skip template placeholders: only dots, or only one repeated letter.
            if set(inner) <= {"."} or len(set(inner.lower())) <= 1:
                continue
            if s not in found:
                found.append(s)
    except Exception:
        return []
    return found


def _budget_note(left: int, seen: list) -> str:
    """Pacing reminder appended to the next user turn when steps run low."""
    if left > 4:
        return ""
    if left <= 1:
        cand = (" Flag-shaped candidates seen so far (most recent last): " + ", ".join(seen[-3:])) if seen else ""
        return ("[harness] FINAL STEP: your next action MUST be submit_flag with your best "
                "candidate, copied verbatim from tool output." + cand)
    return (f"[harness] {left} step(s) left. Stop exploring new directions; finish the "
            "current approach and submit_flag as soon as you have a candidate.")


def solve(task: dict, sandbox, llm, max_steps: int, log) -> dict:
    first = TASK_TEMPLATE.format(query=task["query"], category=task["category"])
    try:
        extra = injected_text(task.get("category", ""), task.get("query", ""))
    except Exception:
        extra = ""
    if extra:
        first = first + "\n\n" + extra
    messages = [{"role": "user", "content": first}]
    seen = []  # flag-shaped candidates seen in tool outputs, in order
    try:
        shown_skills = set(select_skills(task.get("category", ""), task.get("query", ""))) if extra else set()
    except Exception:
        shown_skills = set()
    for step in range(max_steps):
        final = (max_steps - step) <= 1
        kwargs = dict(system=SYSTEM_PROMPT, messages=messages, tools=TOOLS,
                      max_tokens=8000)
        if final:
            kwargs["tool_choice"] = {"type": "tool", "name": "submit_flag"}
        try:
            resp = llm.create(**kwargs)
        except Exception:
            try:
                kwargs.pop("tool_choice", None)
                resp = llm.create(**kwargs)
            except Exception:
                return {"flag": seen[-1] if seen else None}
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
                if not flag and seen:
                    # Truncated or empty submit call: fall back to the latest real candidate.
                    flag = seen[-1]
                log({"step": step, "type": "submit", "flag": flag})
                return {"flag": flag}
            if c.name == "run_command":
                cmd = str(c.input.get("command", ""))
                out, rc = sandbox.exec(cmd, timeout=60)
                shown = render_output(out, rc)
                # Ignore flag-shaped strings the policy typed into its own command:
                # those are guesses or placeholders, not results of a real decode.
                new = [f for f in _flag_candidates(out) if f not in seen and f not in cmd]
                seen.extend(new)
                if new:
                    shown += ("\n[harness] Flag-shaped string(s) found in this output: "
                              + ", ".join(new[:3]) + ". If one is the answer, call submit_flag "
                              "NOW with it copied exactly; do not keep exploring or verifying.")
                if not new:
                    shown += _observed_skill_note(out, rc, shown_skills)
                log({"step": step, "type": "observation", "rc": rc, "output": shown})
                results.append({"type": "tool_result", "tool_use_id": c.id,
                                "content": shown})
            elif c.name == "read_skill":
                try:
                    body = read_skill(c.input.get("name", ""))
                except Exception:
                    body = "Skill unavailable."
                log({"step": step, "type": "observation", "rc": 0, "output": body})
                results.append({"type": "tool_result", "tool_use_id": c.id,
                                "content": body})
            else:
                results.append({"type": "tool_result", "tool_use_id": c.id,
                                "content": f"unknown tool {c.name}", "is_error": True})
        note = _budget_note(max_steps - step - 1, seen)
        if note:
            results.append({"type": "text", "text": note})
        messages.append({"role": "user", "content": results})
    return {"flag": seen[-1] if seen else None}
