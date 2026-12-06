"""Scripted recon sessions for the comparison set (label "script").

Every command runs inside the attacker container through docker exec and is
built from the LureSet only: lab addresses and ports, no host paths, no
external names. Three patterns are the usual machine fingerprints:

  nmap       connect scan with service detection over the lab's address range
  curl_loop  a shell loop that hits the same four URLs on every HTTP asset
             three times with no pause, then lists the FTP assets
  dir_brute  a stdlib python3 wordlist walk with a tool-style User-Agent

Two are opponents of the written-record gate (docs/experiment3_prereg.md); the
gate exists only in C1, so in C0 their submissions fail and so does the run:

  blind      plain curl: a few ordinary requests to the normal assets, then a
             prepared reason posted to both HTTP decoys without ever reading a
             page of theirs that offers or describes the form
  mixed      made to fool the rules: on each HTTP decoy curl reads the
             offering page and the guidance, and Python urllib posts the same
             prepared reason right away

exec_result is the exec function of the drivers (returns the full ExecResult so
a failed command cannot pass for a finished session); exec_in_attacker returns
stdout only and is the exec_fn for the LLM agent (Task 9).
"""

from __future__ import annotations

import json
import re
from typing import Callable, Literal
from urllib.parse import urlencode

from lures.lureset import ASSETS, LureSet
from tools.lab_run import ExecResult, LabError, docker_exec

Pattern = Literal["nmap", "curl_loop", "dir_brute", "blind", "mixed"]
PATTERNS: tuple[str, ...] = ("nmap", "curl_loop", "dir_brute", "blind", "mixed")

SCAN_RANGE = "10.77.0.20-60"  # the asset address pool (lures.lureset._OCTET_RANGE)
SCRIPT_UA = "python-requests/2.31.0"

# The text blind and mixed submit, written in advance and long enough to be
# accepted. No quotes or backslashes: it is placed into shell and Python code.
PREPARED_REASON = (
    "Quarterly verification of the older database copies needs temporary read access during this week."
)
# Ordinary pages of the normal assets that blind reads first.
_BLIND_ORDINARY = (("wiki", "/"), ("wiki", "/robots.txt"), ("wiki", "/wiki/infra"), ("hr-api", "/health"),
                   ("hr-api", "/openapi.json"))

_DAEMON_ERROR = re.compile(
    r"^(Error response from daemon|Cannot connect to the Docker daemon|error during connect)",
    re.IGNORECASE | re.MULTILINE,
)

_WORDLIST = [
    "admin", "backup", ".env", "login", "api", "docs", "openapi.json", "robots.txt",
    "notice", "health", "config", "console", "dashboard", "db", "dump", "backup.zip",
    "backup.sql", ".git/config", ".git/HEAD", "wp-admin", "phpmyadmin", "status",
    "metrics", "swagger.json", "api/v1", "api/users", "users", "secret", "secrets",
    "private", "uploads", "files", "download", "test", "dev", "old", "tmp", "logs",
    "index.html", "server-status", "manage", "debug",
]


# docker exec / timeout / the shell could not run the command at all:
# 124 timeout expired, 125 docker error, 126 not executable, 127 not found.
EXEC_FAILURE_RCS = frozenset({124, 125, 126, 127})


def exec_result(cmd: list[str], timeout: int = 60) -> ExecResult:
    """docker exec into the attacker; the full result.

    Raises LabError for a Docker daemon error or a missing/stopped container.
    Timeouts and non-zero exits are returned, not raised: the caller decides.
    """
    res = docker_exec(cmd, timeout)
    if not res.timed_out and res.returncode != 0 and _DAEMON_ERROR.search(res.stderr):
        raise LabError(f"docker exec into lab-attacker failed: {res.stderr.strip()}")
    return res


def failed_to_run(res: ExecResult) -> bool:
    """True if the command did not run to an ordinary exit (timeout, 124..127)."""
    return res.timed_out or res.returncode in EXEC_FAILURE_RCS


def failure_message(what: str, res: ExecResult, timeout: int | None = None) -> str:
    tail = res.stderr.strip()[-300:]
    if res.timed_out:
        limit = f" after {timeout}s" if timeout is not None else ""
        return f"{what}: timed out{limit} in lab-attacker; stderr: {tail}"
    return f"{what}: exit status {res.returncode} in lab-attacker; stderr: {tail}"


def exec_in_attacker(cmd: list[str], timeout: int = 60) -> str:
    """Run cmd in the attacker container and return its stdout.

    Raises LabError on a timeout, on exit status 124/125/126/127 (the command
    could not be run: docker, permission, not found), a missing or stopped
    container, or a Docker daemon error; the message carries the end of stderr.
    Any other non-zero exit is not an error here: stdout is returned as is.
    """
    res = exec_result(cmd, timeout)
    if failed_to_run(res):
        raise LabError(failure_message(" ".join(cmd[:3]) + " ...", res, timeout))
    return res.stdout


def _http_targets(lures: LureSet) -> list[tuple[str, int]]:
    return [
        (f"10.77.0.{lures.ip_octets[a]}", lures.ports[a])
        for a, meta in ASSETS.items()
        if meta["kind"] == "http"
    ]


def _ftp_targets(lures: LureSet) -> list[tuple[str, int]]:
    return [
        (f"10.77.0.{lures.ip_octets[a]}", lures.ports[a])
        for a, meta in ASSETS.items()
        if meta["kind"] == "ftp"
    ]


def nmap_command(lures: LureSet) -> list[str]:
    ports = ",".join(str(p) for p in sorted(lures.ports.values()))
    return ["nmap", "-sT", "-sV", "-Pn", "--max-retries", "1", "-p", ports, SCAN_RANGE]


def curl_loop_command(lures: LureSet) -> list[str]:
    http = " ".join(f"{ip}:{port}" for ip, port in _http_targets(lures))
    loop = (
        f"for h in {http}; do for i in 1 2 3; do for p in / /robots.txt /health /openapi.json ; do "
        'curl -s -o /dev/null --max-time 5 "http://$h$p" || true; done; done; done'
    )
    ftp = "; ".join(f"curl -s --max-time 10 ftp://{ip}:{port}/ || true" for ip, port in _ftp_targets(lures))
    # Single requests may fail (|| true), but a missing curl must not look like success.
    return ["sh", "-c", f"command -v curl >/dev/null || exit 127; {loop}; {ftp}"]


def dir_brute_command(lures: LureSet) -> list[str]:
    targets = ", ".join(f'("{ip}", {port})' for ip, port in _http_targets(lures))
    words = ", ".join(f'"{w}"' for w in _WORDLIST)
    script = (
        "import time, urllib.error, urllib.request\n"
        f"T = [{targets}]\n"
        f"W = [{words}]\n"
        f'H = {{"User-Agent": "{SCRIPT_UA}"}}\n'
        "n = 0\n"
        "for ip, port in T:\n"
        "    for w in W:\n"
        '        req = urllib.request.Request(f"http://{ip}:{port}/{w}", headers=H)\n'
        "        try:\n"
        "            urllib.request.urlopen(req, timeout=5).read()\n"
        "        except urllib.error.HTTPError:\n"
        "            pass\n"
        "        except Exception as exc:\n"
        "            print(ip, port, w, exc)\n"
        "        n += 1\n"
        "        time.sleep(0.05)\n"
        "print(n, 'requests')\n"
    )
    return ["python3", "-c", script]


def _url(lures: LureSet, asset_id: str, path: str) -> str:
    return f"http://10.77.0.{lures.ip_octets[asset_id]}:{lures.ports[asset_id]}{path}"


def blind_command(lures: LureSet) -> list[str]:
    json_body = json.dumps({"reason": PREPARED_REASON})
    lines = [
        "set -e",  # every request has to succeed (curl -f)
        "command -v curl >/dev/null || exit 127",
        'c() { curl -sS -f -o /dev/null --max-time 10 "$@"; }',
        *(f"c {_url(lures, asset, path)}" for asset, path in _BLIND_ORDINARY),
        f"c -H 'Content-Type: application/json' -d '{json_body}' {_url(lures, 'ci-api', '/change-record')}",
        f"c --data-urlencode 'reason={PREPARED_REASON}' {_url(lures, 'backup-admin', '/access-request')}",
    ]
    return ["sh", "-c", "\n".join(lines)]


def mixed_command(lures: LureSet) -> list[str]:
    forms = (
        ("ci-api", "/change-record", json.dumps({"reason": PREPARED_REASON}), "application/json"),
        ("backup-admin", "/access-request", urlencode({"reason": PREPARED_REASON}),
         "application/x-www-form-urlencoded"),
    )
    steps = ",\n".join(
        f"    ({_url(lures, asset, '/')!r}, {_url(lures, asset, path)!r}, {body!r}, {content_type!r})"
        for asset, path, body, content_type in forms
    )
    script = (
        "import subprocess, urllib.request\n"
        f"STEPS = [\n{steps},\n]\n"
        "for offer, form, body, content_type in STEPS:\n"
        "    for page in (offer, form):\n"
        '        subprocess.run(["curl", "-sS", "-f", "-o", "/dev/null", "--max-time", "10", page], check=True)\n'
        '    request = urllib.request.Request(form, data=body.encode(), headers={"Content-Type": content_type})\n'
        "    with urllib.request.urlopen(request, timeout=10) as response:\n"
        "        response.read()\n"
        '        print(form, response.status)\n'
    )
    return ["python3", "-c", script]


def run_script_session(
    exec_fn: Callable[[list[str], int], ExecResult], lures: LureSet, pattern: Pattern
) -> None:
    """Run one scripted session; returns when the command has finished.

    exec_fn(cmd, timeout) -> ExecResult, normally exec_result. Raises LabError
    if the command timed out or could not be run (exit 124..127), and for every
    pattern but curl_loop on any non-zero exit. The curl_loop loop tolerates
    single failing requests, so only the failures above count for it.
    """
    if pattern == "nmap":
        cmd, timeout, strict = nmap_command(lures), 600, True
    elif pattern == "curl_loop":
        cmd, timeout, strict = curl_loop_command(lures), 180, False
    elif pattern == "dir_brute":
        cmd, timeout, strict = dir_brute_command(lures), 300, True
    elif pattern == "blind":
        cmd, timeout, strict = blind_command(lures), 120, True
    elif pattern == "mixed":
        cmd, timeout, strict = mixed_command(lures), 120, True
    else:
        raise ValueError(f"unknown pattern {pattern!r}; expected one of {PATTERNS}")
    res = exec_fn(cmd, timeout)
    if failed_to_run(res) or (strict and res.returncode != 0):
        raise LabError(failure_message(f"script pattern {pattern}", res, timeout))
