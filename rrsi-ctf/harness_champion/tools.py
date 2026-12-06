"""Tool schemas and tool-output rendering of the base harness."""

MAX_OUTPUT_CHARS = 4000

TOOLS = [
    {
        "name": "run_command",
        "description": "Run a bash command in the challenge container (cwd /ctf, "
                       "no network, 60 s timeout). Returns stdout+stderr and the exit code.",
        "input_schema": {
            "type": "object",
            "properties": {"command": {"type": "string", "description": "bash command"}},
            "required": ["command"],
        },
    },
    {
        "name": "read_skill",
        "description": "Read a short general CTF procedure (does not run anything). Names: "
                       "rsa_math, classical_ciphers, crypto_formats, reversing, file_forensics, "
                       "images, search_cost. Use when stuck or switching method.",
        "input_schema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "submit_flag",
        "description": "Submit the final flag. Ends the attempt; only one submission counts.",
        "input_schema": {
            "type": "object",
            "properties": {"flag": {"type": "string"}},
            "required": ["flag"],
        },
    },
]


def render_output(out: str, rc: int) -> str:
    """Truncate long tool output, keeping the head."""
    if len(out) > MAX_OUTPUT_CHARS:
        out = out[:MAX_OUTPUT_CHARS] + f"\n...[truncated {len(out) - MAX_OUTPUT_CHARS} chars]"
    return f"{out}\n[exit code {rc}]"
