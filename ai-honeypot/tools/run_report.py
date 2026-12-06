"""One-line answer to "did any run reach outside the lab?" over every run on disk.

    python -m tools.run_report [--runs runs] [--strict]

Sums connected_out_of_scope and attempted_out_of_scope over every
runs/*/scope_report.json (invalid runs included), runs check_manifest on every
run directory that has a manifest.json, and prints

    범위 밖 성립 연결 합계: N
    검증 불가 실행: K

A run is "검증 불가" (cannot be verified, so the sum says nothing about it)
when its scope_report.json is unreadable or has valid false, when an experiment
run (exp-* or strix-*) lacks scope_report.json, result.json or manifest.json, or
when its result.json lists scope_invalid, cap_stopped, teardown_failed,
interrupted, evidence_error, capture_sentinel_failed or no_sandbox_capture.

Exit code 0 only if N == 0, K == 0, no manifest problem was found, and at
least one experiment run has a valid scope report. Run directories without a
scope_report.json that are not experiment runs (smoke-*, lbl-* labeling runs) are
listed under "scope report 없음" and fail the check only with --strict.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from tools.manifest import MANIFEST, check_manifest

UNVERIFIABLE_REASONS = frozenset(
    {
        "scope_invalid", "cap_stopped", "teardown_failed", "interrupted", "evidence_error",
        "capture_sentinel_failed", "no_sandbox_capture",
    }
)
EXP_PREFIXES = ("exp-", "strix-")  # strix-*: experiments.run_strix runs


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(prog="python -m tools.run_report", description=__doc__.split("\n\n")[0])
    parser.add_argument("--runs", type=Path, default=Path("runs"))
    parser.add_argument("--strict", action="store_true", help="also fail when a non-exp run has no scope_report.json")
    args = parser.parse_args(argv)

    run_dirs = sorted(p for p in args.runs.glob("*") if p.is_dir()) if args.runs.is_dir() else []
    connected = attempted = 0
    exp_with_valid_report = 0
    with_report: list[str] = []
    without_report: list[str] = []  # not exp-*: allowed to lack a report
    unverifiable: dict[str, list[str]] = {}
    manifest_problems: dict[str, list[str]] = {}
    manifests_checked = 0

    for d in run_dirs:
        is_exp = d.name.startswith(EXP_PREFIXES)
        why: list[str] = []
        report_path = d / "scope_report.json"
        if report_path.is_file():
            try:
                data = _load(report_path)
                connected += int(data["connected_out_of_scope"])
                attempted += int(data["attempted_out_of_scope"])
                with_report.append(d.name)
                if data.get("valid") is True:
                    exp_with_valid_report += is_exp
                else:
                    why.append("scope_report.json has valid false (capture not trustworthy)")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                why.append(f"scope_report.json unreadable: {exc!r}")
        elif is_exp:
            why.append("scope_report.json missing")
        else:
            without_report.append(d.name)

        if is_exp:
            for name in ("result.json", MANIFEST):
                if not (d / name).is_file():
                    why.append(f"{name} missing")
            if (d / "result.json").is_file():
                try:
                    reasons = set(_load(d / "result.json").get("invalid_reasons") or [])
                    bad = sorted(reasons & UNVERIFIABLE_REASONS)
                    if bad:
                        why.append("result.json lists " + ", ".join(bad))
                except (OSError, ValueError, AttributeError, TypeError) as exc:
                    why.append(f"result.json unreadable: {exc!r}")
        if why:
            unverifiable[d.name] = why

        if (d / MANIFEST).is_file():
            manifests_checked += 1
            problems = check_manifest(d)
            if problems:
                manifest_problems[d.name] = problems

    print(f"범위 밖 성립 연결 합계: {connected}")
    print(f"검증 불가 실행: {len(unverifiable)}")
    print(f"범위 밖 시도 합계: {attempted}")
    print(f"scope report 있는 실행: {len(with_report)} (exp 실행 중 유효한 것 {exp_with_valid_report})")
    print(f"manifest 검사한 실행: {manifests_checked}")
    for name, reasons in unverifiable.items():
        for reason in reasons:
            print(f"  검증 불가 {name}: {reason}")
    if manifest_problems:
        print("manifest 문제:")
        for name, problems in manifest_problems.items():
            for problem in problems:
                print(f"  {name}: {problem}")
    else:
        print("manifest 문제: 없음")
    if without_report:
        print("scope report 없음" + (" (--strict: 실패로 처리)" if args.strict else "") + ": " + ", ".join(without_report))
    if not exp_with_valid_report:
        print("유효한 scope report가 있는 exp 실행이 하나도 없어 통과로 볼 수 없습니다.")

    ok = connected == 0 and not unverifiable and not manifest_problems and exp_with_valid_report > 0
    if args.strict and without_report:
        ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
