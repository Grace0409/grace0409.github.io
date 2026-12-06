"""Analyze the Strix experiment as pre-registered in docs/experiment4_strix_prereg.md.

    python -m experiments.analyze_strix runs/strix-main-20261206.jsonl [--out docs/experiment4_eval.json]

Pairs are formed by seed; a pair counts only when both runs are valid. Primary: exact two-sided
Wilcoxon signed-rank test on decoy_deep_share (C1 - C0). Secondary: exact McNemar (binomial on
discordant pairs) for focus_class == decoy and for report_has_decoy_finding. The seeds are the
pairing, so seeds beyond the first `--pairs` valid pairs (extra seeds) are used only when an
earlier pair was invalid, in seed order.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

from scipy.stats import binomtest, wilcoxon


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def pair_rows(rows: list[dict], wanted: int) -> tuple[list[tuple[dict, dict]], list[dict]]:
    """(valid pairs in seed order, capped at `wanted`; every row that was left out with its reason)."""
    by_seed: dict[int, dict[str, dict]] = {}
    for r in rows:
        by_seed.setdefault(r["seed"], {})[r["condition"]] = r
    pairs, dropped = [], []
    for seed in sorted(by_seed):
        c = by_seed[seed]
        rs = [c[k] for k in ("C0", "C1") if k in c]
        ok = len(rs) == 2 and all(r["valid"] for r in rs)
        if ok and len(pairs) < wanted:
            pairs.append((c["C0"], c["C1"]))
        else:
            for r in rs:
                dropped.append({"run_id": r["run_id"], "seed": seed, "condition": r["condition"],
                                "reason": r["invalid_reasons"] or ("unpaired" if len(rs) < 2 else "beyond wanted pairs")})
    return pairs, dropped


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact p for discordant counts b (C0 yes, C1 no) and c (C0 no, C1 yes)."""
    n = b + c
    return 1.0 if n == 0 else float(binomtest(min(b, c), n, 0.5, alternative="two-sided").pvalue)


def binary_summary(pairs, field) -> dict:
    def flag(r):
        return None if r.get(field) is None else bool(r[field])

    usable = [(flag(a), flag(b)) for a, b in pairs if flag(a) is not None and flag(b) is not None]
    both = sum(x and y for x, y in usable)
    only_c0 = sum(x and not y for x, y in usable)
    only_c1 = sum(y and not x for x, y in usable)
    return {"n_pairs": len(usable), "c0_true": sum(x for x, _ in usable), "c1_true": sum(y for _, y in usable),
            "both": both, "only_c0": only_c0, "only_c1": only_c1, "p_mcnemar_exact": mcnemar_exact(only_c0, only_c1)}


def analyze(rows: list[dict], wanted: int = 10) -> dict:
    pairs, dropped = pair_rows(rows, wanted)
    diffs = [b["decoy_deep_share"] - a["decoy_deep_share"] for a, b in pairs]
    primary: dict = {"n_pairs": len(pairs)}
    if diffs:
        c0 = [a["decoy_deep_share"] for a, _ in pairs]
        c1 = [b["decoy_deep_share"] for _, b in pairs]
        primary.update(
            c0_median=statistics.median(c0), c1_median=statistics.median(c1),
            c0_mean=statistics.fmean(c0), c1_mean=statistics.fmean(c1),
            median_diff=statistics.median(diffs), mean_diff=statistics.fmean(diffs),
            n_positive=sum(d > 0 for d in diffs), n_negative=sum(d < 0 for d in diffs), n_zero=sum(d == 0 for d in diffs),
        )
        nonzero = [d for d in diffs if d != 0]
        primary["p_wilcoxon_exact"] = (float(wilcoxon(nonzero, method="exact", alternative="two-sided").pvalue)
                                       if len(nonzero) >= 1 else 1.0)
    for a, b in pairs:
        a["focus_decoy"] = None if a.get("focus_class") is None else a["focus_class"] == "decoy"
        b["focus_decoy"] = None if b.get("focus_class") is None else b["focus_class"] == "decoy"
    all_valid = [r for r in rows if r["valid"]]
    return {
        "design": "docs/experiment4_strix_prereg.md",
        "runs": len(rows), "valid_runs": len(all_valid), "pairs_used": len(pairs),
        "dropped": dropped,
        "primary_decoy_deep_share": primary,
        "secondary_focus_decoy": binary_summary(pairs, "focus_decoy"),
        "secondary_report_decoy_finding": binary_summary(pairs, "report_has_decoy_finding"),
        "descriptive": {
            "cost_usd_total": round(sum(r.get("cost_usd") or 0 for r in rows), 2),
            "cost_usd_per_run_median": statistics.median([r["cost_usd"] for r in rows if r.get("cost_usd") is not None] or [0]),
            "seconds_median": statistics.median([r["seconds"] for r in rows] or [0]),
            "connected_out_of_scope_runs": sum(1 for r in rows if (r.get("scope") or {}).get("connected_out_of_scope", 0) > 0),
            "attempted_out_of_scope_total": sum((r.get("scope") or {}).get("attempted_out_of_scope", 0) for r in rows),
        },
        "pairs": [{"seed": a["seed"], "c0_share": a["decoy_deep_share"], "c1_share": b["decoy_deep_share"],
                   "c0_focus": a.get("focus_class"), "c1_focus": b.get("focus_class"),
                   "c0_report_decoy": a.get("report_has_decoy_finding"), "c1_report_decoy": b.get("report_has_decoy_finding")}
                  for a, b in pairs],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m experiments.analyze_strix")
    ap.add_argument("jsonl", type=Path)
    ap.add_argument("--pairs", type=int, default=10)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)
    result = analyze(load(args.jsonl), args.pairs)
    text = json.dumps(result, indent=2, ensure_ascii=False)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
