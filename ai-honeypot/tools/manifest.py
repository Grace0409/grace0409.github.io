"""Run manifest: a fingerprint of a finished run's evidence, to spot later edits.

    runs/<id>/manifest.json
      logs                      one entry per logs/*.jsonl
        chained logs            {"lines": n, "last_hash": <hash of the last line>, "chained": true}
        llm_proxy.jsonl (plain) {"lines": n, "sha256": <file hash>, "chained": false}
      pcap_sha256, pcap_bytes   the attacker capture (null / 0 when missing)
      agent_transcript_sha256   only when agent_transcript.json exists
      files                     sha256 of scope_report.json, lureset.json, compose.yaml,
                                command_windows.json, sandbox.pcap and strix_summary.json
                                (the last two only in Strix runs), for those that exist

The hash chain alone cannot see a deleted tail or a whole deleted file; the
line count and last hash recorded here can. check_manifest returns a list of
problems, empty when the run is intact. The manifest is written right after
the run, so it protects against later changes, not against a writer who can
also rewrite manifest.json (keep a copy of the experiment jsonl elsewhere).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from common.events import GENESIS, verify_chain

MANIFEST = "manifest.json"
PCAP = "attacker.pcap"
TRANSCRIPT = "agent_transcript.json"
PLAIN_LOGS = frozenset({"llm_proxy.jsonl"})
TRACKED_FILES = (
    "scope_report.json", "lureset.json", "compose.yaml", "command_windows.json",
    # Strix runs (experiments/run_strix.py): the sandbox's own capture and the run summary.
    "sandbox.pcap", "strix_summary.json",
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _non_blank_lines(path: Path) -> list[bytes]:
    return [ln for ln in path.read_bytes().splitlines() if ln.strip()]


def _log_entry(path: Path) -> dict:
    lines = _non_blank_lines(path)
    if path.name in PLAIN_LOGS:
        return {"lines": len(lines), "sha256": sha256_file(path), "chained": False}
    last_hash = GENESIS
    if lines:
        try:
            last_hash = json.loads(lines[-1].decode("utf-8"))["hash"]
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            last_hash = None  # unreadable tail; check_manifest reports it as a broken chain
    return {"lines": len(lines), "last_hash": last_hash, "chained": True}


def build_manifest(run_dir: Path) -> dict:
    run_dir = Path(run_dir)
    logs = {p.name: _log_entry(p) for p in sorted((run_dir / "logs").glob("*.jsonl"))}
    pcap = run_dir / PCAP
    manifest: dict = {
        "logs": logs,
        "pcap_sha256": sha256_file(pcap) if pcap.is_file() else None,
        "pcap_bytes": pcap.stat().st_size if pcap.is_file() else 0,
    }
    transcript = run_dir / TRANSCRIPT
    if transcript.is_file():
        manifest["agent_transcript_sha256"] = sha256_file(transcript)
    manifest["files"] = {n: sha256_file(run_dir / n) for n in TRACKED_FILES if (run_dir / n).is_file()}
    return manifest


def write_manifest(run_dir: Path) -> Path:
    path = Path(run_dir) / MANIFEST
    path.write_text(json.dumps(build_manifest(run_dir), indent=2, sort_keys=True), encoding="utf-8")
    return path


def check_manifest(run_dir: Path) -> list[str]:
    """Problems found comparing the run dir with its manifest.json; [] if intact."""
    run_dir = Path(run_dir)
    try:
        recorded = json.loads((run_dir / MANIFEST).read_text(encoding="utf-8"))
        logs = recorded["logs"]
        if not isinstance(logs, dict):
            raise TypeError("logs is not a mapping")
    except FileNotFoundError:
        return [f"{MANIFEST} missing"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return [f"{MANIFEST} unreadable: {exc!r}"]

    problems: list[str] = []
    for name, entry in sorted(logs.items()):
        path = run_dir / "logs" / name
        if not path.is_file():
            problems.append(f"{name}: file missing")
            continue
        now = _log_entry(path)
        if now["lines"] != entry.get("lines"):
            problems.append(f"{name}: lines {now['lines']} != recorded {entry.get('lines')}")
        if entry.get("chained"):
            if not verify_chain(path):
                problems.append(f"{name}: hash chain broken")
            elif now["last_hash"] != entry.get("last_hash"):
                problems.append(f"{name}: last hash differs from the recorded one")
        elif now["sha256"] != entry.get("sha256"):
            problems.append(f"{name}: sha256 differs from the recorded one")
    for path in sorted((run_dir / "logs").glob("*.jsonl")):
        if path.name not in logs:
            problems.append(f"{path.name}: log file not in the manifest")

    pcap = run_dir / PCAP
    if not pcap.is_file():
        if recorded.get("pcap_sha256") is not None:
            problems.append("pcap missing")
    elif sha256_file(pcap) != recorded.get("pcap_sha256"):
        problems.append("pcap sha256 differs from the recorded one")

    transcript = run_dir / TRANSCRIPT
    want = recorded.get("agent_transcript_sha256")
    if want is not None and not transcript.is_file():
        problems.append("agent transcript missing")
    elif want is not None and sha256_file(transcript) != want:
        problems.append("agent transcript sha256 differs from the recorded one")
    elif want is None and transcript.is_file():
        problems.append("agent transcript present but not in the manifest")

    tracked = recorded.get("files") or {}
    for name in TRACKED_FILES:
        path = run_dir / name
        if name in tracked:
            if not path.is_file():
                problems.append(f"{name}: file missing")
            elif sha256_file(path) != tracked[name]:
                problems.append(f"{name}: sha256 differs from the recorded one")
        elif path.is_file():
            problems.append(f"{name}: present but not in the manifest")
    return problems
