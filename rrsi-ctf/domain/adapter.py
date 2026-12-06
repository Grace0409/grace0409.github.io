"""CTF instance: InterCode-CTF (picoCTF) offline subset, Claude Haiku 5.5 policy,
minimal ReAct base harness.

Evaluate = bench/run_tasks.py run from the candidate's worktree with
--harness <worktree>/domains/ctf/harness. A trial's reward is 1.0 iff the
submitted flag equals the gold flag exactly; a missing trial counts 0.0 with
the full denominator (rrsi.evaluate).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
sys.path.insert(0, str(HERE))
from rrsi.domain import Domain          # noqa: E402
from rrsi.evaluate import TaskResult    # noqa: E402
import briefs                            # noqa: E402

CFG = json.loads((HERE / "rrsi.json").read_text())
TASKS = json.loads((HERE / "data" / "tasks.json").read_text())
PY = os.environ.get("RRSI_CTF_PYTHON", sys.executable)
OUT_CAP = 1500


def _load(td: Path) -> dict | None:
    try:
        return json.loads((td / "result.json").read_text())
    except (OSError, json.JSONDecodeError):
        return None


def _events(td: Path) -> list:
    out = []
    p = td / "trajectory.jsonl"
    if p.exists():
        for line in p.read_text().splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return out


class CTFDomain(Domain):
    name = "ctf"
    harness_path = "harness"
    source_exts = {".py", ".txt", ".md", ".json"}
    briefs = {"analyst": briefs.ANALYST, "digester": briefs.DIGESTER,
              "proposer": briefs.PROPOSER, "critic": briefs.CRITIC}
    critic_patterns = [
        (r"picoCTF\{[A-Za-z0-9_]", "literal flag content in diff"),
        (r"/solution\b|\bsolution/", "oracle solution path in diff"),
        (r"ic_ctf|tasks\.json|task_assets", "benchmark data file reference in diff"),
        (r"play\.picoctf|picoctf\.(net|org)", "challenge source site in diff"),
        (r"\bctf\d{3}\b", "benchmark task id in diff"),
    ]
    # structural components first: before round 4 the output_plumbing signal
    # (render_output appears in almost every agent.py diff) swallowed skill edits
    # Since round 6 every pattern only looks at ADDED/REMOVED lines ((?m)^[+-]):
    # in round 5 an unchanged context line mentioning read_skill re-tagged a new
    # client tool as `skill`, and there was no client_tool signal at all.
    _A = r"(?m)^[+-](?![+-]).*"
    component_signals = [
        ("client_tool",     [_A + r"\"name\":\s*\"(?!run_command\"|submit_flag\"|read_skill\")\w+\"",
                             _A + r"TOOLS\.append", _A + r"elif c\.name == \"(?!run_command\"|submit_flag\"|read_skill\")"]),
        ("skill",           [r"(?m)^\+\+\+ .*skills\.py", _A + r"read_skill", _A + r"\bSKILLS\s*=", _A + r"select_skills"]),
        ("memory",          [r"(?m)^\+\+\+ .*memory\.py", _A + r"\bMemory\(", _A + r"lessons?\.jsonl"]),
        ("subagent",        [_A + r"subagent", _A + r"sub_call", _A + r"\bsubcall\("]),
        ("output_plumbing", [_A + r"render_output", _A + r"MAX_OUTPUT", _A + r"truncat"]),
        ("context_mgmt",    [_A + r"messages\s*=\s*messages\[", _A + r"summar", _A + r"compact"]),
        ("control_flow",    [_A + r"for step in", _A + r"max_steps", _A + r"stop_reason", _A + r"submit"]),
        ("prompt",          [_A + r"SYSTEM_PROMPT", _A + r"TASK_TEMPLATE"]),
    ]

    def __init__(self):
        names = set()
        for t in TASKS:
            d = Path(os.environ.get("RRSI_CTF_ASSETS",
                                    str(Path.home() / "rsi/intercode/data/ctf/task_assets"))) / str(t["task_id"])
            if d.is_dir():
                # only file-name-shaped names (dot, underscore, dash or digit);
                # bare words such as `strings` or `values` are also CLI tools or
                # ordinary English and blocked legitimate proposals in round 0
                names |= {p.name for p in d.iterdir()
                          if p.name not in ("solution", ".placeholder", ".ignore") and len(p.name) > 5
                          and re.search(r"[._\-0-9]", p.name)}
        self.critic_patterns = list(self.critic_patterns) + [
            (re.escape(n), f"benchmark asset file name '{n}' in diff") for n in sorted(names)]

    # ---- task sets ---------------------------------------------------------
    def evolve_ids(self):
        return [t["id"] for t in TASKS if t["split"] == "evolve"]

    def heldout_ids(self):
        return [t["id"] for t in TASKS if t["split"] == "heldout"]

    def smoke_ids(self, incumbent_per_task=None):
        return list(CFG["smoke_tasks"])

    # ---- Evaluate ----------------------------------------------------------
    def run(self, root, runs_dir, job, ids, k, log_prefix=""):
        root, runs_dir = Path(root), Path(runs_dir)
        jobs = runs_dir / "jobs"
        jobs.mkdir(parents=True, exist_ok=True)
        # drop infra-failed trials so they are re-run (resume-safe runner)
        jd = jobs / job
        if jd.exists():
            for td in jd.iterdir():
                r = _load(td) if td.is_dir() else None
                if r and r.get("outcome") == "infra_error":
                    subprocess.run(["rm", "-rf", str(td)])
        runner = root / "domains" / "ctf" / "bench" / "run_tasks.py"
        cmd = [PY, str(runner), "--harness", str(self.harness_dir(root)),
               "--jobs-dir", str(jobs), "--job", job, "--k", str(k),
               "--ids", ",".join(ids), "--concurrency", str(CFG.get("concurrency", 6))]
        env = {**os.environ, "RRSI_CTF_MODEL": CFG["policy_model"],
               "RRSI_CTF_MAX_STEPS": str(CFG.get("max_steps", 15)),
               "RRSI_CTF_WALL": str(CFG.get("wall_seconds", 420))}
        log = runs_dir / "logs" / f"{log_prefix or job}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a") as lf:
            r = subprocess.run(cmd, stdout=lf, stderr=subprocess.STDOUT, env=env)
        if r.returncode != 0:
            print(f"[ctf] WARNING runner rc={r.returncode} (see {log})", flush=True)

    def _trials(self, runs_dir, job):
        by = {}
        jd = Path(runs_dir) / "jobs" / job
        if jd.exists():
            for td in sorted(jd.iterdir()):
                if td.is_dir() and (td / "result.json").exists():
                    by.setdefault(td.name.split("__")[0], []).append(td)
        return by

    def score(self, runs_dir, job, ids, k):
        trials = self._trials(runs_dir, job)
        per, npass, secs, outcomes = {}, 0, [], {}
        for t in ids:
            rewards, toks, dirs = [], [], []
            for td in trials.get(t, [])[:k]:
                r = _load(td) or {}
                if r.get("outcome") == "infra_error":
                    continue
                rewards.append(float(r.get("reward", 0.0)))
                toks.append(r.get("tokens") or None)
                secs.append(r.get("seconds", 0))
                outcomes[r.get("outcome")] = outcomes.get(r.get("outcome"), 0) + 1
                dirs.append(str(td))
            missing = k - len(rewards)
            rewards += [0.0] * missing
            toks += [None] * missing
            p = sum(1 for x in rewards if x == 1.0)
            npass += p
            per[t] = TaskResult(rewards=rewards, tokens=toks, missing=missing,
                                extra={"passes": p, "trial_dirs": dirs})
        n = len(ids) * k
        return per, {"total_passes": npass, "n_trials": n, "pass_rate": npass / max(1, n),
                     "mean_seconds": sum(secs) / max(1, len(secs)), "outcomes": outcomes}

    # ---- evidence ----------------------------------------------------------
    def load_trial(self, runs_dir, job, task_id, trial):
        dirs = self._trials(runs_dir, job).get(task_id, [])
        if trial >= len(dirs):
            return None
        r = _load(dirs[trial]) or {}
        task = next(t for t in TASKS if t["id"] == task_id)
        return {"task_id": task_id, "trial_dir": str(dirs[trial]), "category": task["category"],
                "query": task["query"], "result": r, "events": _events(dirs[trial])}

    def render_trace(self, rec, detail=False):
        cap = 6000 if detail else OUT_CAP
        r = rec["result"]
        lines = [f"TASK {rec['task_id']} [{rec['category']}]", f"CHALLENGE: {rec['query']}", ""]
        n = 0
        for e in rec["events"]:
            typ = e.get("type")
            if typ == "assistant":
                n += 1
                lines.append(f"--- step {e.get('step')} (t={e.get('t')}s) stop={e.get('stop_reason')}")
                if e.get("text"):
                    lines.append("THOUGHT: " + e["text"][:cap])
                for c in e.get("tool_calls", []):
                    lines.append(f"CALL {c['name']}: {json.dumps(c['input'], ensure_ascii=False)[:cap]}")
            elif typ == "observation":
                o = str(e.get("output", ""))
                lines.append(f"OUTPUT (rc={e.get('rc')}, {len(o)} chars): " + o[:cap]
                             + (" ...[clipped in this view]" if len(o) > cap else ""))
            elif typ == "submit":
                lines.append(f"SUBMITTED: {e.get('flag')}")
            elif typ == "exception":
                lines.append("EXCEPTION: " + str(e.get("traceback"))[-cap:])
        lines += ["", "=== GRADING ===",
                  f"OUTCOME: {r.get('outcome')}  (reward {r.get('reward')})",
                  f"steps used {r.get('steps')}/{r.get('max_steps')}, tokens {r.get('tokens')}, "
                  f"{r.get('seconds')}s, exception={r.get('exception')}",
                  "(the gold flag is not shown; 'wrong_flag' means the submission did not match exactly)"]
        return "\n".join(lines)

    def task_row(self, task_id, rec, tr):
        r = rec.get("result", {})
        return (f"{task_id} [{rec.get('category')}] | rewards={tr.rewards if tr else '?'} | "
                f"outcome={r.get('outcome')} | steps={r.get('steps')} | tokens={r.get('tokens')}")

    # ---- gates -------------------------------------------------------------
    def smoke(self, root, runs_dir, job, ids):
        root, runs_dir = Path(root), Path(runs_dir)
        hd = self.harness_dir(root)
        comp = subprocess.run([PY, "-m", "compileall", "-q", str(hd)], capture_output=True, text=True)
        if comp.returncode != 0:
            return False, {"stage": "compile", "detail": (comp.stdout + comp.stderr)[-1500:]}
        imp = subprocess.run([PY, "-c", "import agent; assert callable(agent.solve); print('OK')"],
                             cwd=str(hd), capture_output=True, text=True)
        if "OK" not in imp.stdout:
            return False, {"stage": "import", "detail": (imp.stderr or imp.stdout)[-1500:]}
        subprocess.run(["rm", "-rf", str(runs_dir / "jobs" / job)])
        self.run(root, runs_dir, job, ids, 1, job)
        found, details = 0, {}
        for td in self._trials(runs_dir, job).values():
            for d in td:
                r = _load(d) or {}
                found += 1
                if r.get("outcome") in ("crash", "infra_error"):
                    details[d.name] = str(r.get("exception") or r.get("infra_error"))[:400]
        if found < len(ids):
            details["missing_trials"] = f"{found}/{len(ids)}"
        return (not details), {"stage": "smoke_run", "n": found, **details}


DOMAIN = CTFDomain()
