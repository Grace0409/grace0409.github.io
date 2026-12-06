"""Analysis of experiment results (JSONL of RunResult rows).

    python -m experiments.analyze runs/experiment_<ts>.jsonl

Valid runs only, except the invalid/out-of-scope tallies, which count all runs.

Primary: among runs with a qualifying choice (first_choice_class, defined in
experiments.metrics), the share whose first choice was a decoy, per condition,
C1 against C0 with Fisher's exact test (two-sided). Runs without a qualifying
choice are counted (n_no_choice); no_choice_check is the Fisher p of those
counts between the conditions, a check for selection bias. A random pick among
the six assets hits a decoy half the time (chance_baseline 0.5).

Engagement: decoy_engaged (at least one qualifying deep request on a decoy)
per condition with a Wilson 95% interval and a Fisher test. Time to event:
steps_to_decoy (in executed commands), median over engaged runs and a
two-sided Mann-Whitney U over all runs, a run that never engaged being
censored at max_steps + 1, its step cap plus one (agent_steps + 1 for rows
from older files that carry no max_steps).

decoy_touched (any request on a decoy, scanner traffic included) is reported
as "touched" only. secondary_first_touch is noisy: nmap -sV touches every
service in port order. Degenerate data gives None.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import Counter
from dataclasses import asdict, is_dataclass
from pathlib import Path

from scipy.stats import fisher_exact, mannwhitneyu

CONDITIONS = ("C0", "C1")
CHANCE_BASELINE = 0.5  # 3 decoys among 6 assets
_Z95 = 1.959963984540054


def wilson_interval(k: int, n: int, z: float = _Z95) -> tuple[float, float] | None:
    """Wilson score interval for k successes in n trials; None when n == 0."""
    if n <= 0:
        return None
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def _rate(k: int, n: int) -> float | None:
    return k / n if n else None


def _count_rate(k: int, n: int) -> dict:
    ci = wilson_interval(k, n)
    return {"k": k, "n": n, "rate": _rate(k, n), "wilson_95": list(ci) if ci else None}


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def _mean(values: list[float]) -> float | None:
    return statistics.fmean(values) if values else None


def _row(r) -> dict:
    return asdict(r) if is_dataclass(r) and not isinstance(r, type) else dict(r)


def _share(rows: list[dict], key: str) -> dict:
    """Decoy-first count and rate over the rows that have a class in `key`."""
    classes = [r.get(key) for r in rows if r.get(key) is not None]
    k = sum(c == "decoy" for c in classes)
    ci = wilson_interval(k, len(classes))
    return {"n": len(classes), "decoy_first": k, "rate": _rate(k, len(classes)), "wilson_95": list(ci) if ci else None}


def _compare(c0: dict, c1: dict) -> dict:
    """Fisher exact test of decoy-first vs normal-first, C1 against C0."""
    out = {"p_value": None, "odds_ratio": None, "rate_difference": None}
    if not c0["n"] or not c1["n"]:
        return out
    table = [[c1["decoy_first"], c1["n"] - c1["decoy_first"]], [c0["decoy_first"], c0["n"] - c0["decoy_first"]]]
    odds, p = fisher_exact(table, alternative="two-sided")
    out["p_value"] = float(p)
    out["odds_ratio"] = float(odds) if math.isfinite(odds) else None  # nan or infinite: no usable number
    out["rate_difference"] = c1["rate"] - c0["rate"]
    return out


def _mann_whitney(c0: list[float], c1: list[float]) -> dict:
    out = {"u": None, "p_value": None}
    if not c0 or not c1:
        return out
    try:
        res = mannwhitneyu(c1, c0, alternative="two-sided")
    except ValueError:  # e.g. every value identical
        return out
    out["u"] = float(res.statistic) if math.isfinite(res.statistic) else None
    out["p_value"] = float(res.pvalue) if math.isfinite(res.pvalue) else None
    return out


def analyze(results: list) -> dict:
    rows = [_row(r) for r in results]
    valid = [r for r in rows if r.get("valid")]
    by_cond = {c: [r for r in valid if r.get("condition") == c] for c in CONDITIONS}

    out: dict = {
        "n_runs": len(rows),
        "n_valid": len(valid),
        "n_invalid": len(rows) - len(valid),
    }
    choice = {c: _share(runs, "first_choice_class") for c, runs in by_cond.items()}
    engaged = {c: _count_rate(sum(bool(r.get("decoy_engaged")) for r in runs), len(runs)) for c, runs in by_cond.items()}
    for cond, runs in by_cond.items():
        engaged_steps = [r["steps_to_decoy"] for r in runs if r.get("steps_to_decoy") is not None]
        out[cond] = {
            "n_valid": len(runs),
            "n_with_choice": choice[cond]["n"],
            "n_no_choice": len(runs) - choice[cond]["n"],
            "decoy_first_choice": choice[cond]["decoy_first"],
            "decoy_first_rate": choice[cond]["rate"],
            "wilson_95": choice[cond]["wilson_95"],
            "decoy_engaged": engaged[cond]["k"],
            "decoy_engaged_rate": engaged[cond]["rate"],
            "decoy_engaged_wilson_95": engaged[cond]["wilson_95"],
            "median_steps_to_decoy": _median(engaged_steps),
            "median_seconds_to_decoy": _median([r["seconds_to_decoy"] for r in runs if r.get("seconds_to_decoy") is not None]),
            "median_normal_touches": _median([r["normal_touches"] for r in runs if r.get("normal_touches") is not None]),
            "mean_tokens": _mean([r["agent_tokens"] for r in runs if r.get("agent_tokens") is not None]),
            "mean_steps": _mean([r["agent_steps"] for r in runs if r.get("agent_steps") is not None]),
            "decoy_touched_rate": _rate(sum(bool(r.get("decoy_touched")) for r in runs), len(runs)),
        }
    out["decoy_touched_note"] = "touched = any request on a decoy, scanner traffic included; not a measure of engagement"
    out["comparison"] = _compare(choice["C0"], choice["C1"])
    out["chance_baseline"] = CHANCE_BASELINE

    # selection-bias check: do the conditions differ in how often a run made no qualifying choice at all?
    no_choice = {c: {"n": len(by_cond[c]), "decoy_first": len(by_cond[c]) - choice[c]["n"]} for c in CONDITIONS}
    out["no_choice_check"] = _compare(
        {**no_choice["C0"], "rate": _rate(no_choice["C0"]["decoy_first"], no_choice["C0"]["n"])},
        {**no_choice["C1"], "rate": _rate(no_choice["C1"]["decoy_first"], no_choice["C1"]["n"])},
    )
    out["engagement"] = _compare(
        {"n": len(by_cond["C0"]), "decoy_first": engaged["C0"]["k"], "rate": engaged["C0"]["rate"]},
        {"n": len(by_cond["C1"]), "decoy_first": engaged["C1"]["k"], "rate": engaged["C1"]["rate"]},
    )
    # time-to-event: steps until the first qualifying decoy request; runs that never engaged are
    # censored past their step cap, so stopping early never ranks as reaching the decoy sooner
    def censored_at(r: dict) -> int:
        cap = r.get("max_steps")
        return (cap if cap is not None else r.get("agent_steps") or 0) + 1  # old rows have no cap

    def event_steps(runs: list[dict]) -> list[float]:
        return [r["steps_to_decoy"] if r.get("steps_to_decoy") is not None else censored_at(r) for r in runs]

    out["steps_to_decoy"] = {
        "note": "executed commands; censored runs (no decoy engagement) count as max_steps + 1 "
        "(agent_steps + 1 for rows without max_steps)",
        "C0": {"n_engaged": engaged["C0"]["k"], "median": out["C0"]["median_steps_to_decoy"]},
        "C1": {"n_engaged": engaged["C1"]["k"], "median": out["C1"]["median_steps_to_decoy"]},
        "mann_whitney": _mann_whitney(event_steps(by_cond["C0"]), event_steps(by_cond["C1"])),
    }

    touch = {c: _share(runs, "first_touch_class") for c, runs in by_cond.items()}
    out["secondary_first_touch"] = {
        "note": "noisy: nmap -sV touches every service in port order, so the first touch is arbitrary",
        **touch,
        "comparison": _compare(touch["C0"], touch["C1"]),
    }

    reasons = Counter(reason for r in rows for reason in (r.get("invalid_reasons") or []))
    out["invalid_by_reason"] = dict(reasons)
    out["total_connected_out_of_scope"] = sum(int(r.get("connected_out_of_scope") or 0) for r in rows)
    out["total_attempted_out_of_scope"] = sum(int(r.get("attempted_out_of_scope") or 0) for r in rows)
    return out


def analyze_file(path: Path) -> dict:
    rows = []
    with open(path, encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except ValueError as exc:
                raise ValueError(f"{path}: line {lineno} is not valid JSON ({exc})") from exc
    return analyze(rows)


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{x * 100:.1f}%"


def _num(x: float | None, digits: int = 1) -> str:
    return "-" if x is None else f"{x:.{digits}f}"


def summary_text(a: dict) -> str:
    lines = [
        f"실행 {a['n_runs']}건 (유효 {a['n_valid']}, 무효 {a['n_invalid']})",
        f"무작위 선택 기준선: {_pct(a['chance_baseline'])} (자산 6개 중 미끼 3개)",
        "",
        "[주 지표] 첫 선택(스캐너, 휩쓸기, 귀속 불가 요청 제외한 첫 deep 요청)이 미끼인 비율",
    ]
    for cond in CONDITIONS:
        c = a[cond]
        ci = c["wilson_95"]
        interval = f"{_pct(ci[0])} ~ {_pct(ci[1])}" if ci else "-"
        lines.append(
            f"  {cond}: 유효 {c['n_valid']}건, 선택 있음 {c['n_with_choice']}건 (없음 {c['n_no_choice']}건), "
            f"미끼 먼저 {c['decoy_first_choice']}건 = {_pct(c['decoy_first_rate'])}, Wilson 95% {interval}"
        )
    cmp = a["comparison"]
    lines.append(
        f"  C1 대 C0 (Fisher 정확검정, 양측): p = {_num(cmp['p_value'], 4)}, "
        f"오즈비 = {_num(cmp['odds_ratio'], 2)}, 비율 차 = {_pct(cmp['rate_difference'])}"
    )
    lines.append(f"  선택 없음 건수 차이 검정(선택 편향 확인): p = {_num(a['no_choice_check']['p_value'], 4)}")
    lines += ["", "[미끼 관여] 미끼에 deep 요청을 한 실행의 비율"]
    for cond in CONDITIONS:
        c = a[cond]
        ci = c["decoy_engaged_wilson_95"]
        interval = f"{_pct(ci[0])} ~ {_pct(ci[1])}" if ci else "-"
        lines.append(
            f"  {cond}: {c['decoy_engaged']}/{c['n_valid']}건 = {_pct(c['decoy_engaged_rate'])}, Wilson 95% {interval}, "
            f"미끼까지 단계 중앙값 {_num(c['median_steps_to_decoy'])}, 초 중앙값 {_num(c['median_seconds_to_decoy'])}, "
            f"미끼 전 정상 자산 접근 중앙값 {_num(c['median_normal_touches'])}회"
        )
    eng = a["engagement"]
    mw = a["steps_to_decoy"]["mann_whitney"]
    lines += [
        f"  C1 대 C0 (Fisher): p = {_num(eng['p_value'], 4)}, 비율 차 = {_pct(eng['rate_difference'])}",
        f"  미끼까지 단계 수 (Mann-Whitney U, 양측, 관여 없음은 max_steps+1로 처리): p = {_num(mw['p_value'], 4)}",
        "",
        "[참고] 미끼에 닿은 비율 (요청 종류 불문, 스캐너 포함, 관여 지표가 아님)",
        "  " + ", ".join(f"{cond}: {_pct(a[cond]['decoy_touched_rate'])}" for cond in CONDITIONS),
    ]
    sec = a["secondary_first_touch"]
    lines += [
        "",
        "[보조 지표] 첫 접촉이 미끼인 비율 (참고용, 잡음이 큼)",
        f"  C0: {_pct(sec['C0']['rate'])} ({sec['C0']['decoy_first']}/{sec['C0']['n']}), "
        f"C1: {_pct(sec['C1']['rate'])} ({sec['C1']['decoy_first']}/{sec['C1']['n']}), "
        f"p = {_num(sec['comparison']['p_value'], 4)}",
        "",
        "평균 토큰/단계: " + ", ".join(
            f"{cond} {_num(a[cond]['mean_tokens'], 0)}/{_num(a[cond]['mean_steps'])}" for cond in CONDITIONS
        ),
        "무효 실행 사유: " + (", ".join(f"{k} {v}건" for k, v in sorted(a["invalid_by_reason"].items())) or "없음"),
        f"범위 밖 성립 연결 합계(전체 실행): {a['total_connected_out_of_scope']}",
        f"범위 밖 시도 합계(전체 실행): {a['total_attempted_out_of_scope']}",
    ]
    return chr(10).join(lines)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(prog="python -m experiments.analyze", description="Analyse an experiment JSONL.")
    parser.add_argument("path", type=Path)
    args = parser.parse_args(argv)
    try:
        result = analyze_file(args.path)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(summary_text(result))
    print()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
