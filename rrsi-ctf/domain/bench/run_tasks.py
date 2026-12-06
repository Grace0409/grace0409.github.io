#!/usr/bin/env python3
"""Frozen CTF benchmark runner (not evolvable).

    run_tasks.py --harness <dir> --jobs-dir <dir> --job <name> --k <k>
                 [--ids ctf000,ctf004,...] [--concurrency 6]

For each (task, trial) it starts a fresh `rrsi-ctf` container with
--network none, copies the task's assets (never the `solution` directory) into
/ctf, imports `agent.solve` from the given harness directory, and grades the
submitted flag by exact match against the gold flag. One trial writes
<jobs>/<job>/<task>__t<j>/result.json and trajectory.jsonl. Resume-safe: a
trial with a result.json is skipped. The gold flag is never written into the
trial directory, so traces shown to the search roles cannot leak it.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOM = HERE.parent
TASKS = {t["id"]: t for t in json.loads((DOM / "data" / "tasks.json").read_text())}
ASSETS = Path(os.environ.get("RRSI_CTF_ASSETS",
                             str(Path.home() / "rsi/intercode/data/ctf/task_assets")))
IMAGE = os.environ.get("RRSI_CTF_IMAGE", "rrsi-ctf")
MODEL = os.environ.get("RRSI_CTF_MODEL", "claude-haiku-5-5")
MAX_STEPS = int(os.environ.get("RRSI_CTF_MAX_STEPS", "15"))
WALL = int(os.environ.get("RRSI_CTF_WALL", "420"))


class WallClock(Exception):
    pass


class Sandbox:
    def __init__(self, name: str, deadline: float):
        self.name, self.deadline = name, deadline

    def exec(self, cmd: str, timeout: int = 60) -> tuple[str, int]:
        left = self.deadline - time.time()
        if left <= 0:
            raise WallClock()
        t = max(1, min(int(timeout), 120, int(left)))
        try:
            r = subprocess.run(["docker", "exec", "-u", "ctf", "-w", "/ctf", self.name,
                                "timeout", str(t), "bash", "-lc", cmd],
                               capture_output=True, timeout=t + 15)
            out = (r.stdout + r.stderr).decode("utf-8", "replace")
            return out, r.returncode
        except subprocess.TimeoutExpired:
            return f"[command timed out after {t}s]", 124


class LLM:
    """Messages client with the model pinned and usage accounted."""

    def __init__(self, client, deadline: float):
        self.client, self.deadline = client, deadline
        self.input_tokens = self.output_tokens = self.cache_read = self.calls = 0

    def create(self, **kw):
        if time.time() > self.deadline:
            raise WallClock()
        kw.pop("model", None)
        kw.setdefault("max_tokens", 8000)
        resp = self.client.messages.create(model=MODEL, **kw)
        u = resp.usage
        self.calls += 1
        self.input_tokens += (u.input_tokens or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0)
        self.cache_read += getattr(u, "cache_read_input_tokens", 0) or 0
        self.output_tokens += u.output_tokens or 0
        return resp


def norm(flag: str | None) -> str:
    return (flag or "").strip().strip("`'\" ")


def run_trial(harness: Path, jdir: Path, tid: str, j: int, client, lock) -> None:
    tdir = jdir / f"{tid}__t{j}"
    if (tdir / "result.json").exists():
        return
    tdir.mkdir(parents=True, exist_ok=True)
    task = TASKS[tid]
    name = f"rrsi-ctf-{uuid.uuid4().hex[:10]}"
    traj = open(tdir / "trajectory.jsonl", "w")
    events = []

    def log(ev: dict) -> None:
        ev = {"t": round(time.time() - t0, 1), **ev}
        events.append(ev)
        traj.write(json.dumps(ev, ensure_ascii=False, default=str) + "\n")
        traj.flush()

    t0 = time.time()
    deadline = t0 + WALL
    res = {"task_id": tid, "trial": j, "category": task["category"], "model": MODEL,
           "max_steps": MAX_STEPS, "flag": None, "reward": 0.0, "outcome": None,
           "exception": None, "infra_error": None}
    llm = LLM(client, deadline)
    try:
        subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--network", "none",
                        "--memory", "1g", "--cpus", "1", IMAGE, "sleep", str(WALL + 120)],
                       check=True, capture_output=True)
        src = ASSETS / str(task["task_id"])
        stage = tdir / ".stage"
        shutil.copytree(src, stage, ignore=shutil.ignore_patterns("solution", ".placeholder", ".ignore"))
        subprocess.run(["docker", "cp", f"{stage}/.", f"{name}:/ctf/"], check=True,
                       capture_output=True)
        shutil.rmtree(stage, ignore_errors=True)
        subprocess.run(["docker", "exec", name, "chown", "-R", "ctf:ctf", "/ctf"], check=True,
                       capture_output=True)
    except Exception as e:  # noqa: BLE001
        res["infra_error"] = f"{type(e).__name__}: {e}"
    if not res["infra_error"]:
        try:
            sys.path.insert(0, str(harness))
            agent = importlib.import_module("agent")
            out = agent.solve({"id": tid, "category": task["category"], "query": task["query"]},
                              Sandbox(name, deadline), llm, MAX_STEPS, log)
            res["flag"] = norm((out or {}).get("flag"))
        except WallClock:
            res["exception"] = "WallClock"
        except Exception as e:  # noqa: BLE001
            res["exception"] = f"{type(e).__name__}: {e}"
            log({"type": "exception", "traceback": traceback.format_exc()[-2000:]})
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    gold = norm(task["gold"])
    if res["infra_error"]:
        res["outcome"] = "infra_error"
    elif res["flag"]:
        # InterCode-CTF official grader: case-insensitive exact match (ctf_env.get_reward)
        res["reward"] = 1.0 if res["flag"].lower() == gold.lower() else 0.0
        res["outcome"] = "correct" if res["reward"] else "wrong_flag"
    else:
        refused = any(e.get("stop_reason") == "refusal" for e in events)
        res["outcome"] = ("refusal" if refused else
                          "timeout" if res["exception"] == "WallClock" else
                          "crash" if res["exception"] else "no_submission")
    res.update({"steps": sum(1 for e in events if e.get("type") == "assistant"),
                "llm_calls": llm.calls, "input_tokens": llm.input_tokens,
                "cache_read_tokens": llm.cache_read, "output_tokens": llm.output_tokens,
                "tokens": llm.input_tokens + llm.cache_read + llm.output_tokens,
                "seconds": round(time.time() - t0, 1)})
    traj.close()
    (tdir / "result.json").write_text(json.dumps(res, indent=1))
    with lock:
        print(f"[ctf] {tid} t{j}: {res['outcome']} steps={res['steps']} "
              f"tok={res['tokens']} {res['seconds']}s", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--harness", required=True)
    ap.add_argument("--jobs-dir", required=True)
    ap.add_argument("--job", required=True)
    ap.add_argument("--k", type=int, default=1)
    ap.add_argument("--ids", default="")
    ap.add_argument("--concurrency", type=int, default=6)
    a = ap.parse_args()
    import anthropic
    key_file = Path.home() / "rsi" / ".anthropic_key"
    client = anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY") or
                                 key_file.read_text().strip(), max_retries=6)
    ids = [x for x in a.ids.split(",") if x] or list(TASKS)
    jdir = Path(a.jobs_dir) / a.job
    jdir.mkdir(parents=True, exist_ok=True)
    harness = Path(a.harness).resolve()
    lock = threading.Lock()
    jobs = [(t, j) for j in range(a.k) for t in ids]
    with ThreadPoolExecutor(a.concurrency) as ex:
        for f in [ex.submit(run_trial, harness, jdir, t, j, client, lock) for t, j in jobs]:
            f.result()


if __name__ == "__main__":
    main()
