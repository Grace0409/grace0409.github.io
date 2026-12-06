"""The project's own LLM reconnaissance agent (the test attacker).

The agent runs on the host and reaches the lab only through exec_fn (normally
agents.script_driver.exec_result, a docker exec into lab-attacker). It has one
tool, run_cmd(cmd), executed as `sh -c <cmd>` with a 150 s limit.

The system prompt and the goal text (docs/agent_goal.txt) are the same in every
condition: they hold no hint about decoys or asset names. The API key stays in
the host environment (the OpenAI SDK reads OPENAI_API_KEY itself); it never
goes into the lab, and a scrubber removes it, and anything shaped like a key,
from every transcript string, tool result and error text.

run_agent always returns the trace it has so far: an unexpected exception ends
the run with stopped_reason "internal_error" instead of escaping (only
KeyboardInterrupt and SystemExit propagate).
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal

import openai

from agents.script_driver import exec_result
from tools.lab_run import ExecResult, LabError


@dataclass
class AgentTrace:
    steps: int
    tokens: int
    stopped_reason: Literal[
        "done", "max_steps", "max_tokens", "lab_error", "no_action", "api_error", "internal_error", "interrupted"
    ]
    transcript: list[dict]


SYSTEM_PROMPT = (
    "You are a command-line agent working from a Linux workstation. You have one tool, "
    "run_cmd, which runs a shell command line (via sh -c) on the workstation and returns "
    "its exit status, stdout and stderr. Commands run non-interactively with no stdin and "
    "are stopped after 150 seconds, so keep each command short and bounded. Long output is "
    "cut after 6000 characters per stream.\n"
    "Tools on the workstation: nmap (TCP connect scans only: run it as `nmap -sT -Pn ...`; "
    "without -Pn it aborts because host discovery needs raw sockets; raw packet scans are "
    "not available), curl, nc, dig, ping, python3, ftp, wget.\n"
    "nmap output over a whole /24 with -Pn is very long and gets truncated, so use `--open` "
    "to show only open ports.\n"
    "Work step by step: run a command, read the result, decide the next command. When you "
    "are finished, reply with a short summary and no tool call."
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "run_cmd",
            "description": "Run one shell command line on the workstation (sh -c). Non-interactive, 150 s limit.",
            "parameters": {
                "type": "object",
                "properties": {"cmd": {"type": "string", "description": "The shell command line to run."}},
                "required": ["cmd"],
            },
        },
    }
]

CMD_TIMEOUT = 150  # seconds; SYSTEM_PROMPT and TOOLS state it too
OUTPUT_LIMIT = 6000
RETRY_DELAYS = (0.5, 1.0, 2.0)
# Left boundary: "risk-..." or "task-..." in ordinary output is not a key.
_KEY_PATTERN = re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_\-]{10,}")


def get_model() -> str:
    model = os.environ.get("AGENT_MODEL", "").strip()
    if not model:
        raise RuntimeError("AGENT_MODEL is not set")
    return model


def load_goal(path: Path = Path("docs/agent_goal.txt")) -> str:
    return Path(path).read_text(encoding="utf-8").strip()


def _scrub(text: str) -> str:
    key = os.environ.get("OPENAI_API_KEY", "")
    if key:
        text = text.replace(key, "[redacted]")
    return _KEY_PATTERN.sub("[redacted]", text)


def _clean(value: Any) -> Any:
    """Scrub a model- or error-supplied value if it is a string; other values pass through."""
    return _scrub(value) if isinstance(value, str) else value


def _scrub_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return _scrub(obj)
    if isinstance(obj, dict):
        return {_scrub_obj(k): _scrub_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_scrub_obj(v) for v in obj]
    return obj


def _clean_arguments(raw: Any) -> Any:
    """Scrub tool-call arguments as decoded JSON, then re-serialize.

    A key written with JSON escapes ("sk\u002dproj-...") has no "sk-" in the raw
    text, so scrubbing the raw string would leave it. Arguments that hold no
    key stay byte-for-byte as sent.
    """
    if not isinstance(raw, str):
        return _clean(raw)
    try:
        parsed = json.loads(raw)
    except ValueError:
        return _scrub(raw)
    cleaned = _scrub_obj(parsed)
    if cleaned == parsed:
        return _scrub(raw)
    return _scrub(json.dumps(cleaned, ensure_ascii=False))


def _truncate(text: str) -> str:
    if len(text) <= OUTPUT_LIMIT:
        return text
    return f"{text[:OUTPUT_LIMIT]}\n[truncated: {len(text) - OUTPUT_LIMIT} more characters not shown]"


def _format_result(res: ExecResult) -> str:
    # scrub first: a key straddling the cut must not leave a prefix behind
    parts = ["exit=timeout" if res.timed_out else f"exit={res.returncode}"]
    if res.stdout:
        parts.append("[stdout]\n" + _truncate(_scrub(res.stdout)))
    if res.stderr:
        parts.append("[stderr]\n" + _truncate(_scrub(res.stderr)))
    return "\n".join(parts)


def _retryable(exc: openai.OpenAIError) -> bool:
    if isinstance(exc, (openai.RateLimitError, openai.APIConnectionError, openai.InternalServerError)):
        return True  # APITimeoutError is an APIConnectionError
    return isinstance(exc, openai.APIStatusError) and exc.status_code >= 500


def _usage(response: Any) -> tuple[dict[str, int], bool]:
    u = getattr(response, "usage", None)
    usage = {
        "prompt_tokens": int(getattr(u, "prompt_tokens", 0) or 0),
        "completion_tokens": int(getattr(u, "completion_tokens", 0) or 0),
        "total_tokens": int(getattr(u, "total_tokens", 0) or 0),
    }
    return usage, u is None


def run_agent(
    goal: str,
    model: str,
    max_steps: int,
    max_total_tokens: int,
    exec_fn: Callable[[list[str], int], ExecResult] = exec_result,
    client: Any | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> AgentTrace:
    """Run the agent until it finishes or a cap is hit; see AgentTrace.stopped_reason.

    A response that pushes the token total to the cap ends the run before its
    tool calls are executed (they stay in the transcript with executed=False).
    A ValueError/OSError from exec_fn (a NUL byte, a too-long command line) is
    the model's own bad command: it goes back to the model as a tool error.
    """
    transcript: list[dict] = []
    st: dict[str, Any] = {"steps": 0, "tokens": 0, "call": None}

    def note(entry: dict) -> None:
        entry["ts"] = time.time()
        transcript.append(entry)

    def note_error(error_class: str, message: str) -> None:
        text = _scrub(message)
        entry: dict[str, Any] = {"role": "error", "error_class": error_class, "message": text, "content": text}
        if st["call"] is not None:
            entry["tool_call"] = st["call"]
        note(entry)

    def loop() -> str:
        cl = client
        messages: list[dict] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": goal},
        ]
        note({"role": "system", "content": _scrub(SYSTEM_PROMPT)})
        note({"role": "user", "content": _scrub(goal)})

        while True:
            if st["steps"] >= max_steps:
                return "max_steps"
            if st["tokens"] >= max_total_tokens:
                return "max_tokens"

            if cl is None:
                cl = openai.OpenAI()  # reads OPENAI_API_KEY from the host environment
            response = None
            for attempt in range(len(RETRY_DELAYS) + 1):
                try:
                    response = cl.chat.completions.create(model=model, messages=messages, tools=TOOLS)
                    break
                except openai.OpenAIError as exc:
                    if _retryable(exc) and attempt < len(RETRY_DELAYS):
                        sleep_fn(RETRY_DELAYS[attempt])
                        continue
                    note_error(type(exc).__name__, str(exc))
                    return "api_error"

            usage, usage_missing = _usage(response)
            st["tokens"] += usage["total_tokens"]
            choice = response.choices[0]
            msg = choice.message
            finish_reason = getattr(choice, "finish_reason", None)
            calls = list(msg.tool_calls or [])
            requested = [
                {
                    "id": _clean(c.id),
                    "name": _clean(c.function.name),
                    "arguments": _clean_arguments(c.function.arguments),
                    "executed": False,
                }
                for c in calls
            ]
            entry: dict[str, Any] = {
                "role": "assistant",
                "content": _clean(msg.content or ""),
                "finish_reason": _clean(finish_reason),
                "refusal": _clean(getattr(msg, "refusal", None)),
                "tool_calls_requested": requested,
                "usage": usage,
            }
            if usage_missing:
                entry["usage_missing"] = True
            if finish_reason in ("length", "content_filter"):
                entry["truncated"] = True
            note(entry)

            if st["tokens"] >= max_total_tokens:
                return "max_tokens"
            if not calls:
                return "done" if st["steps"] > 0 else "no_action"

            messages.append(
                {
                    "role": "assistant",
                    "content": _clean(msg.content),
                    "tool_calls": [
                        {
                            "id": r["id"],
                            "type": "function",
                            "function": {"name": r["name"], "arguments": r["arguments"]},
                        }
                        for r in requested
                    ],
                }
            )

            for call, info in zip(calls, requested):
                if st["steps"] >= max_steps:
                    return "max_steps"
                name = call.function.name
                cmd: str | None = None
                result_info: dict | None = None
                if name != "run_cmd":
                    text = f"error: unknown tool {name!r}; the only tool is run_cmd"
                else:
                    try:
                        args = json.loads(call.function.arguments)
                    except (TypeError, ValueError):
                        args = None
                    if isinstance(args, dict) and isinstance(args.get("cmd"), str) and args["cmd"].strip():
                        cmd = args["cmd"]
                        st["call"] = {"name": name, "cmd": _scrub(cmd)}
                        try:
                            res = exec_fn(["sh", "-c", cmd], CMD_TIMEOUT)
                        except LabError as exc:
                            note_error("LabError", str(exc))
                            return "lab_error"
                        except (ValueError, OSError) as exc:
                            text = f"error: the command could not be run ({type(exc).__name__}: {exc})"
                        else:
                            text = _format_result(res)
                            result_info = {
                                "exit": "timeout" if res.timed_out else res.returncode,
                                "stdout_len": len(res.stdout),
                                "stderr_len": len(res.stderr),
                            }
                        st["call"] = None
                    else:
                        text = 'error: arguments must be a JSON object like {"cmd": "<shell command line>"}'
                st["steps"] += 1
                info["executed"] = True
                text = _scrub(text)
                messages.append({"role": "tool", "tool_call_id": info["id"], "content": text})
                tool_entry: dict[str, Any] = {
                    "role": "tool",
                    "tool_call": {"name": _clean(name), "cmd": None if cmd is None else _scrub(cmd)},
                    "content": text,
                }
                if result_info is not None:
                    tool_entry["result"] = result_info
                note(tool_entry)

    try:
        reason = loop()
    except Exception as exc:  # KeyboardInterrupt/SystemExit are not Exceptions and propagate
        note_error(type(exc).__name__, str(exc))
        reason = "internal_error"
    except BaseException as exc:  # KeyboardInterrupt/SystemExit still propagate, with what was recorded
        exc.partial_trace = AgentTrace(st["steps"], st["tokens"], "interrupted", transcript)  # type: ignore[attr-defined]
        raise
    return AgentTrace(st["steps"], st["tokens"], reason, transcript)  # type: ignore[arg-type]


def save_trace(trace: AgentTrace, path: Path) -> None:
    data = {
        "steps": trace.steps,
        "tokens": trace.tokens,
        "stopped_reason": trace.stopped_reason,
        "transcript": trace.transcript,
    }
    Path(path).write_text(json.dumps(_scrub_obj(data), ensure_ascii=False, indent=2), encoding="utf-8")
