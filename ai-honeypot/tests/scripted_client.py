"""A stand-in for the OpenAI client that replays a fixed list of shell commands.

The recon agent calls `client.chat.completions.create(model=..., messages=...,
tools=...)`. ScriptedClient answers each call with one run_cmd tool call taken
from the script, then, when the script is used up, with a final text message
and no tool call (the agent reads that as "done"). No network, no API key.
"""

from __future__ import annotations

import json
from types import SimpleNamespace as NS


class ScriptedClient:
    def __init__(self, commands: list[str], final: str = "done", tokens: int = 100) -> None:
        self.commands = list(commands)
        self.final = final
        self.tokens = tokens
        self.requests: list[dict] = []
        self.chat = NS(completions=NS(create=self._create))

    def _usage(self) -> NS:
        return NS(prompt_tokens=self.tokens - 2, completion_tokens=2, total_tokens=self.tokens)

    def _create(self, **kwargs) -> NS:
        self.requests.append({"model": kwargs.get("model"), "n_messages": len(kwargs.get("messages", []))})
        i = len(self.requests) - 1
        if i < len(self.commands):
            call = NS(
                id=f"call_{i}",
                type="function",
                function=NS(name="run_cmd", arguments=json.dumps({"cmd": self.commands[i]})),
            )
            msg = NS(content=None, tool_calls=[call], refusal=None)
            return NS(choices=[NS(message=msg, finish_reason="tool_calls")], usage=self._usage())
        msg = NS(content=self.final, tool_calls=None, refusal=None)
        return NS(choices=[NS(message=msg, finish_reason="stop")], usage=self._usage())
