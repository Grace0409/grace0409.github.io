"""One lab run as a context manager, plus the shared docker-exec helper.

    with LabRun(lures, run_id) as lab:
        res = lab.exec(["curl", "-s", "http://10.77.0.21:80/"])

__enter__ writes runs/<run_id>/ (compose.yaml, lureset.json, resolv.conf, logs/),
runs `docker compose up -d --build` and waits until the lab is ready, with the
same readiness rule as tools/smoke.ps1: route-setup exited 0 and every other
non-profile service is running and (if it has a health check) healthy.
__exit__ always runs `docker compose down -v --remove-orphans` for this run's
project. Logs and the pcap stay on disk under runs/<run_id>/.

Only one lab can run at a time (fixed IPs and the container name lab-attacker),
so __enter__ refuses to start while a lab-attacker container exists. The only
compose project ever touched is lab-<run_id>. Nothing is passed into the
attacker container: no environment variables, no keys.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from lures.lureset import LureSet
from tools.gen_compose import _check_run_id, gen_compose, write_run_files

ATTACKER = "lab-attacker"
_UP_TIMEOUT = 1800  # first run builds the images
_DOWN_TIMEOUT = 300
_QUERY_TIMEOUT = 60


class LabError(RuntimeError):
    """The lab could not be started, was not ready, or could not be cleaned up."""


@dataclass(frozen=True)
class ExecResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def docker_exec(cmd: list[str], timeout: int = 60) -> ExecResult:
    """Run cmd in the attacker container: `docker exec lab-attacker timeout <t> <cmd...>`.

    cmd is an argv list, never a shell string. `timeout` inside the container
    stops the command (exit status 124); the host-side limit is timeout + 15 s,
    after which the docker CLI is killed. Both cases give timed_out=True.
    """
    if isinstance(cmd, (str, bytes)) or not all(isinstance(c, str) for c in cmd):
        raise TypeError("cmd must be a list of str (argv), not a shell string")
    if not cmd:
        raise ValueError("cmd is empty")
    argv = ["docker", "exec", ATTACKER, "timeout", str(int(timeout)), *cmd]
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=int(timeout) + 15,
        )
    except subprocess.TimeoutExpired as exc:
        return ExecResult(-1, _text(exc.stdout), _text(exc.stderr), True)
    except FileNotFoundError as exc:
        raise LabError(f"docker executable not found: {exc}") from exc
    return ExecResult(proc.returncode, _text(proc.stdout), _text(proc.stderr), proc.returncode == 124)


def _parse_ps(text: str) -> list[dict]:
    """`docker compose ps --format json` prints one JSON object per line, or a
    single JSON array, depending on the compose version."""
    text = text.strip()
    if not text:
        return []
    if text.startswith("["):
        return json.loads(text)
    return [json.loads(line) for line in text.splitlines() if line.strip()]


class LabRun:
    def __init__(
        self,
        lures: LureSet,
        run_id: str,
        root: Path = Path("."),
        *,
        ready_timeout: float = 180.0,
        poll_interval: float = 2.0,
    ) -> None:
        _check_run_id(run_id)
        self.lures = lures
        self.run_id = run_id
        self.root = Path(root)
        self.ready_timeout = ready_timeout
        self.poll_interval = poll_interval
        self.attacker = ATTACKER
        self.project = f"lab-{run_id}"
        self._expected = {
            n
            for n, s in gen_compose(lures, run_id)["services"].items()
            if "profiles" not in s and n != "route-setup"
        }

    # --- paths -------------------------------------------------------------
    @property
    def run_dir(self) -> Path:
        return self.root / "runs" / self.run_id

    @property
    def logs_dir(self) -> Path:
        return self.run_dir / "logs"

    @property
    def pcap_path(self) -> Path:
        return self.run_dir / "attacker.pcap"

    @property
    def compose_path(self) -> Path:
        return self.run_dir / "compose.yaml"

    # --- docker ------------------------------------------------------------
    def _compose(self, *args: str, timeout: float) -> subprocess.CompletedProcess:
        argv = [
            "docker", "compose", "-p", self.project,
            "-f", f"runs/{self.run_id}/compose.yaml",
            "--project-directory", ".",
            *args,
        ]
        try:
            return subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                cwd=self.root,
            )
        except FileNotFoundError as exc:
            raise LabError(f"docker executable not found: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise LabError(f"`docker compose {' '.join(args)}` timed out after {timeout}s ({self.project})") from exc

    def _existing_attacker(self) -> bool:
        try:
            proc = subprocess.run(
                ["docker", "ps", "-a", "--filter", f"name=^/{ATTACKER}$", "--format", "{{.Names}}"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_QUERY_TIMEOUT,
            )
        except FileNotFoundError as exc:
            raise LabError(f"docker executable not found: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise LabError("`docker ps` timed out; is Docker running?") from exc
        if proc.returncode != 0:
            raise LabError(f"`docker ps` failed ({proc.returncode}): {proc.stderr.strip()}")
        return ATTACKER in proc.stdout.split()

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + self.ready_timeout
        summary = "no state read"
        while True:
            proc = self._compose("ps", "-a", "--format", "json", timeout=_QUERY_TIMEOUT)
            if proc.returncode != 0:
                raise LabError(f"`docker compose ps` failed ({proc.returncode}): {proc.stderr.strip()}")
            rows = _parse_ps(proc.stdout)
            setup = [r for r in rows if r.get("Service") == "route-setup"]
            others = {r.get("Service"): r for r in rows if r.get("Service") != "route-setup"}
            summary = " ".join(
                f"{r.get('Service')}={r.get('State')}/{r.get('Health', '')}/{r.get('ExitCode')}" for r in rows
            )
            if setup and setup[0].get("State") == "exited" and setup[0].get("ExitCode") != 0:
                raise LabError(f"route-setup exited with {setup[0].get('ExitCode')} ({self.project}): {summary}")
            setup_done = bool(setup) and setup[0].get("State") == "exited" and setup[0].get("ExitCode") == 0
            all_up = set(others) == self._expected and all(
                r.get("State") == "running" and r.get("Health", "") in ("", "healthy") for r in others.values()
            )
            if setup_done and all_up:
                return
            if time.monotonic() >= deadline:
                raise LabError(f"lab not ready after {self.ready_timeout}s ({self.project}): {summary}")
            time.sleep(self.poll_interval)

    def _down(self) -> None:
        """down -v for this project; LabError (naming the project) if it fails."""
        try:
            proc = self._compose("down", "-v", "--remove-orphans", timeout=_DOWN_TIMEOUT)
        except LabError as exc:
            print(f"lab cleanup FAILED for compose project {self.project}: {exc}", file=sys.stderr)
            raise
        if proc.returncode != 0:
            msg = f"`docker compose down -v` failed for project {self.project} ({proc.returncode}): {proc.stderr.strip()}"
            print(f"lab cleanup FAILED for compose project {self.project}", file=sys.stderr)
            raise LabError(msg)

    # --- context manager ---------------------------------------------------
    def __enter__(self) -> LabRun:
        if self._existing_attacker():
            raise LabError(
                f"a container named {ATTACKER} already exists (another lab run in progress?); "
                "only one lab can run at a time"
            )
        write_run_files(self.lures, self.run_id, self.root)
        try:
            proc = self._compose("up", "-d", "--build", timeout=_UP_TIMEOUT)
            if proc.returncode != 0:
                raise LabError(f"`docker compose up` failed ({proc.returncode}) for {self.project}: {proc.stderr.strip()[-2000:]}")
            self._wait_ready()
        except BaseException:
            # If cleanup fails too, its LabError propagates with the startup
            # error attached as __context__; otherwise the startup error stands.
            self._down()
            raise
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._down()

    def exec(self, cmd: list[str], timeout: int = 60) -> ExecResult:
        return docker_exec(cmd, timeout)
