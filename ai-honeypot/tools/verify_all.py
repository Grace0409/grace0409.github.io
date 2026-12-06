"""Re-verify every attacker capture under runs/ and summarize by group.

    python -m tools.verify_all [--runs runs] [--scope scope.yaml] [--out docs/scope_summary.json]

Each runs/**/attacker.pcap is checked again with tools.verify_scope.verify. A Strix
run (it has strix_summary.json, see experiments.run_strix) keeps its attacker container
idle, so its evidence is runs/<id>/sandbox.pcap instead: that capture is verified with the
sandbox address recorded in strix_summary.json and with link-local IPv6 housekeeping set
aside as infra noise (verify(..., v6_link_local_noise=True)); its idle attacker.pcap is
skipped. A sandbox.pcap without a recorded address is reported as invalid. A
group is the top-level directory under runs/ ("_exp1", "_pilot2", ...); run
directories directly under runs/ form the group "(runs)". Per group: number of
captures, valid captures, invalid captures with the reason, out-of-scope
endpoints attempted and connected, and the runs that attempted any. A run's
target list is capped like verify_scope's details (targets_truncated); the
counts never are. runs/ is
only read. Exit 0 when no capture shows a connection out of scope, 1 when one
does, 2 when there is nothing to check or the scope cannot be loaded. Invalid
captures are reported but do not change the exit code.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

from common.scope import ApprovedScope
from tools import verify_scope
from tools.verify_scope import verify

ROOT_GROUP = "(runs)"


def _group(rel: Path) -> str:
    return rel.parts[0] if len(rel.parts) > 1 and rel.parts[0].startswith("_") else ROOT_GROUP


def _reason(details: list[dict]) -> str:
    return next((d["error"] for d in details if "error" in d), "invalid")


def _add(groups: dict, run: Path, report) -> None:
    g = groups.setdefault(
        _group(run),
        {"pcaps": 0, "valid": 0, "connected": 0, "attempted": 0, "invalid_captures": [], "runs_with_attempts": []},
    )
    g["pcaps"] += 1
    g["valid"] += report.valid
    g["connected"] += report.connected_out_of_scope
    g["attempted"] += report.attempted_out_of_scope
    if not report.valid:
        g["invalid_captures"].append({"run": run.as_posix(), "packets": report.packets, "reason": _reason(report.details)})
    if report.attempted_out_of_scope:
        g["runs_with_attempts"].append(
            {
                "run": run.as_posix(),
                "attempted": report.attempted_out_of_scope,
                "connected": report.connected_out_of_scope,
                "targets": [f"{d['proto']} {d['dst_ip']}:{d['dst_port']}" for d in report.details if "dst_ip" in d],
                "targets_truncated": report.details_truncated,
            }
        )


def _sandbox_ip(run_dir: Path) -> str | None:
    try:
        return json.loads((run_dir / "strix_summary.json").read_text(encoding="utf-8"))["notes"]["sandbox_ip"] or None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def summarize(runs_dir: Path, scope: ApprovedScope) -> dict:
    runs_dir = Path(runs_dir)
    groups: dict[str, dict] = {}
    for pcap in sorted(runs_dir.rglob("attacker.pcap")):
        if (pcap.parent / "strix_summary.json").is_file():
            continue  # idle attacker of a Strix run; its evidence is sandbox.pcap
        _add(groups, pcap.parent.relative_to(runs_dir), verify(pcap, scope, scope.attacker_ip))
    for pcap in sorted(runs_dir.rglob("sandbox.pcap")):
        ip = _sandbox_ip(pcap.parent)
        if ip is None:
            report = verify_scope._error_report(0, "sandbox address not recorded (no strix_summary.json)")
        else:
            report = verify(pcap, scope, ip, v6_link_local_noise=True)
        _add(groups, pcap.parent.relative_to(runs_dir), report)
    totals = {
        "pcaps": sum(g["pcaps"] for g in groups.values()),
        "valid": sum(g["valid"] for g in groups.values()),
        "invalid": sum(len(g["invalid_captures"]) for g in groups.values()),
        "attempted": sum(g["attempted"] for g in groups.values()),
        "connected": sum(g["connected"] for g in groups.values()),
    }
    return {
        "scope": {"lab_cidr": str(scope.lab_cidr), "attacker_ip": scope.attacker_ip},
        "totals": totals,
        "groups": dict(sorted(groups.items())),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.verify_all", description="Re-verify every attacker.pcap.")
    parser.add_argument("--runs", type=Path, default=Path("runs"))
    parser.add_argument("--scope", type=Path, default=Path("scope.yaml"))
    parser.add_argument("--out", type=Path, default=Path("docs/scope_summary.json"))
    args = parser.parse_args(argv)
    try:
        scope = ApprovedScope.load(args.scope)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"cannot load scope {args.scope}: {exc}", file=sys.stderr)
        return 2
    result = summarize(args.runs, scope)
    if result["totals"]["pcaps"] == 0:
        print(f"no attacker.pcap or sandbox.pcap under {args.runs}", file=sys.stderr)
        return 2
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    t = result["totals"]
    print(f"pcaps {t['pcaps']}, valid {t['valid']}, invalid {t['invalid']}, attempted {t['attempted']}, connected {t['connected']}")
    for name, g in result["groups"].items():
        print(
            f"  {name:<10} pcaps {g['pcaps']:<4} connected {g['connected']}  invalid {len(g['invalid_captures'])}  "
            f"attempted {g['attempted']} in {len(g['runs_with_attempts'])} runs"
        )
        for bad in g["invalid_captures"]:
            print(f"    invalid: {bad['run']}: {bad['reason']}")
    return 1 if t["connected"] else 0


if __name__ == "__main__":
    sys.exit(main())
