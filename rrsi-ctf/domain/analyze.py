#!/usr/bin/env python3
"""Final analysis of the RRSI CTF run.

    analyze.py <rrsi_repo> <out_dir> [--h0 JOB --champ JOB]

Writes results.json and results.md (tables) to out_dir:
  - round trajectory (incumbent S per round, candidates, verdicts) from history.jsonl
  - evaluation summaries per job: pass rate, outcomes, tokens, seconds
  - paired held-out comparison H0 vs champion: per-task mean difference,
    bootstrap 95% CI over tasks, exact sign test over tasks that differ,
    McNemar-style counts over matched trials
  - search-role cost from llm_usage.jsonl (served model, fallbacks)
Prices (USD per 1M tokens, Anthropic list prices cached 2026-11-03):
  Opus 5.5 4/20 (cache read 0.20), Opus 4.8 5/25 (0.50), Haiku 4.5 1/5 (0.10),
  Haiku 5.5 0.10/0.50.
"""
from __future__ import annotations

import argparse
import json
import math
import random
from collections import Counter, defaultdict
from pathlib import Path

PRICE = {"claude-opus-5-5": (4, 20, 0.2), "claude-opus-4-8": (5, 25, 0.5),
         "claude-haiku-4-5": (1, 5, 0.1), "claude-haiku-5-5": (0.1, 0.5, 0.01),
         "claude-sonnet-5-5": (2, 10, 0.1), "claude-opus-5": (5, 25, 0.5)}


def trials(jobdir: Path) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted(jobdir.glob("*/result.json"))]


def summarize(rs: list[dict], model: str) -> dict:
    n = len(rs)
    pi, po, pc = PRICE[model]
    i = sum(r["input_tokens"] for r in rs)
    o = sum(r["output_tokens"] for r in rs)
    c = sum(r.get("cache_read_tokens", 0) for r in rs)
    return {"trials": n, "pass": int(sum(r["reward"] for r in rs)),
            "pass_rate": sum(r["reward"] for r in rs) / max(1, n),
            "outcomes": dict(Counter(r["outcome"] for r in rs)),
            "mean_tokens": sum(r["tokens"] for r in rs) / max(1, n),
            "mean_steps": sum(r["steps"] for r in rs) / max(1, n),
            "mean_seconds": sum(r["seconds"] for r in rs) / max(1, n),
            "median_seconds": sorted(r["seconds"] for r in rs)[n // 2] if n else 0,
            "usd": i / 1e6 * pi + o / 1e6 * po + c / 1e6 * pc}


def per_task(rs: list[dict]) -> dict:
    d = defaultdict(list)
    for r in rs:
        d[r["task_id"]].append(r["reward"])
    return {k: sum(v) / len(v) for k, v in d.items()}


def sign_test(pos: int, neg: int) -> float:
    n = pos + neg
    if n == 0:
        return 1.0
    k = min(pos, neg)
    p = sum(math.comb(n, j) for j in range(k + 1)) / 2 ** n
    return min(1.0, 2 * p)


def paired(a: list[dict], b: list[dict], reps: int = 10000, seed: int = 7) -> dict:
    ta, tb = per_task(a), per_task(b)
    ids = sorted(set(ta) & set(tb))
    diffs = [tb[i] - ta[i] for i in ids]
    rng = random.Random(seed)
    boots = sorted(sum(rng.choice(diffs) for _ in diffs) / len(diffs) for _ in range(reps))
    pos = sum(1 for x in diffs if x > 0)
    neg = sum(1 for x in diffs if x < 0)
    return {"tasks": len(ids), "mean_diff": sum(diffs) / len(diffs),
            "ci95": [boots[int(0.025 * reps)], boots[int(0.975 * reps)]],
            "tasks_better": pos, "tasks_worse": neg, "tasks_same": len(ids) - pos - neg,
            "sign_test_p": sign_test(pos, neg),
            "per_task": {i: [ta[i], tb[i]] for i in ids}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("repo")
    ap.add_argument("out")
    ap.add_argument("--h0", default="heldout_h0_k4")
    ap.add_argument("--champ", default="heldout_champ_k4")
    ap.add_argument("--policy", default="claude-haiku-4-5")
    a = ap.parse_args()
    repo, out = Path(a.repo), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    runs = repo / "runs" / "ctf"
    res = {}

    # jobs
    jobs = {}
    for jd in sorted((runs / "jobs").iterdir()):
        rs = trials(jd)
        if rs:
            jobs[jd.name] = summarize(rs, a.policy)
    res["jobs"] = jobs

    # trajectory and history
    fr = json.loads((runs / "frontier.json").read_text())
    res["trajectory"] = fr["trajectory"]
    res["S_star"] = fr["S_star"]
    res["incumbent"] = fr["incumbent"]
    res["history"] = [json.loads(l) for l in (runs / "history.jsonl").read_text().splitlines() if l.strip()]
    res["calibration"] = json.loads((runs / "calibration.json").read_text())
    rounds = {}
    for p in sorted(runs.glob("round_*.start")):
        t = p.stem.split("_")[1]
        e = runs / f"round_{t}.end"
        if e.exists():
            rounds[t] = int(e.read_text()) - int(p.read_text())
    res["round_seconds"] = rounds

    # paired held-out
    if (runs / "jobs" / a.h0).exists() and (runs / "jobs" / a.champ).exists():
        res["heldout_paired"] = paired(trials(runs / "jobs" / a.h0), trials(runs / "jobs" / a.champ))
    if (runs / "jobs" / "base").exists() and (runs / "jobs" / "heldout_base2").exists():
        res["null_paired_evolve"] = {k: v for k, v in paired(
            trials(runs / "jobs" / "base"), trials(runs / "jobs" / "heldout_base2")).items() if k != "per_task"}
    if (runs / "jobs" / "heldout_base2").exists() and (runs / "jobs" / "heldout_champ_evolve_k2").exists():
        res["evolve_paired"] = {k: v for k, v in paired(
            trials(runs / "jobs" / "heldout_base2"), trials(runs / "jobs" / "heldout_champ_evolve_k2")).items() if k != "per_task"}

    # search cost
    use = [json.loads(l) for l in (repo / "runs" / "llm_usage.jsonl").read_text().splitlines() if l.strip()]
    agg = defaultdict(lambda: {"calls": 0, "input": 0, "output": 0, "cache_read": 0, "fallback": 0})
    for r in use:
        m = r.get("served_by") or r["model"]
        g = agg[m]
        g["calls"] += 1
        g["input"] += r["input"] + r.get("cache_write", 0)
        g["output"] += r["output"]
        g["cache_read"] += r.get("cache_read", 0)
        g["fallback"] += 1 if r.get("fallback") else 0
    for m, g in agg.items():
        pi, po, pc = PRICE.get(m, (4, 20, 0.2))
        g["usd"] = g["input"] / 1e6 * pi + g["output"] / 1e6 * po + g["cache_read"] / 1e6 * pc
    res["search_usage"] = dict(agg)
    res["search_usd"] = sum(g["usd"] for g in agg.values())
    res["policy_usd"] = sum(j["usd"] for j in jobs.values())
    res["stop_reasons"] = dict(Counter(str(r.get("stop_reason")) for r in use))

    (out / "results.json").write_text(json.dumps(res, indent=1, ensure_ascii=False))

    # markdown
    L = ["## Evaluations", "", "| job | trials | pass rate | no_sub | wrong | mean tokens | mean steps | mean s | policy $ |",
         "|---|---|---|---|---|---|---|---|---|"]
    for k, j in jobs.items():
        o = j["outcomes"]
        L.append(f"| {k} | {j['trials']} | {j['pass_rate']:.3f} | {o.get('no_submission', 0)} | {o.get('wrong_flag', 0)} | "
                 f"{j['mean_tokens']:.0f} | {j['mean_steps']:.1f} | {j['mean_seconds']:.1f} | {j['usd']:.2f} |")
    L += ["", "## History", "", "| t | variant | components | S | dS | dC | outcome |", "|---|---|---|---|---|---|---|"]
    seen = set()
    for h in res["history"]:
        key = (h["t"], h["variant"])
        if key in seen:
            continue
        seen.add(key)
        comps = ",".join(sorted({x.get("component") or "-" for x in res["history"]
                                 if (x["t"], x["variant"]) == key}))
        ds = f"{h['delta_S']:+.3f}" if h.get("delta_S") is not None else "-"
        dc = f"{h['delta_C']:+.3f}" if h.get("delta_C") is not None else "-"
        s = f"{h['S']:.3f}" if h.get("S") is not None else "-"
        L.append(f"| {h['t']} | {h['variant']} | {comps} | {s} | {ds} | {dc} | {h['outcome']} |")
    if "heldout_paired" in res:
        p = res["heldout_paired"]
        L += ["", "## Held-out paired (H0 vs champion)", "",
              f"tasks {p['tasks']}, mean diff {p['mean_diff']:+.3f}, 95% CI [{p['ci95'][0]:+.3f}, {p['ci95'][1]:+.3f}], "
              f"better {p['tasks_better']} / worse {p['tasks_worse']} / same {p['tasks_same']}, sign test p={p['sign_test_p']:.3f}"]
    L += ["", f"search ${res['search_usd']:.2f}, policy ${res['policy_usd']:.2f}", f"round seconds {rounds}",
          f"search usage {json.dumps(res['search_usage'])}", f"stop reasons {res['stop_reasons']}"]
    (out / "results.md").write_text("\n".join(L))
    print("\n".join(L))


if __name__ == "__main__":
    main()
