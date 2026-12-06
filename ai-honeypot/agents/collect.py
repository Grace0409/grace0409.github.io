"""Collect labeled comparison sessions.

    python -m agents.collect --source script --pattern nmap --count 5
    python -m agents.collect --source human_sim --count 5
    python -m agents.collect --source human_real

Each session is one lab run (tools.lab_run.LabRun). Logs and the pcap stay
under runs/<run_id>/; one row per finished run goes to runs/labels.csv with the
columns run_id,label,source,condition,seed. The row is written only after the
run ended without a LabError, so a failed run never gets a label.

Sources: script (--pattern nmap|curl_loop|dir_brute|blind|mixed; the last two
submit to the written-record gate and need C1), human_sim (a simulator,
temporary), human_real (hold mode: you drive the attacker shell by hand).
"llm" is a valid label but its source is added with the agent runner later.
"""

from __future__ import annotations

import argparse
import csv
import random
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable

from agents.human_sim import simulate_human_session
from agents.script_driver import PATTERNS, exec_result, run_script_session
from classifier.features import APP_EVENT_TYPES
from classifier.sessions import load_run_events
from lures.lureset import build_lures
from tools.gen_compose import _check_run_id
from tools.lab_run import LabError, LabRun

LABEL_FOR_SOURCE = {
    "script": "script",
    "human_sim": "human",
    "human_real": "human",
    "llm": "llm",
}
SOURCES_AVAILABLE = ("script", "human_sim", "human_real")
# A run is labeled only if it left real data: at least this many app-layer
# events (http_request, ftp_command) in the service logs, and a pcap holding
# more than its 24-byte file header.
MIN_APP_EVENTS = {"script": 5, "human_sim": 5, "human_real": 1}
PCAP_HEADER_BYTES = 24
CSV_COLUMNS = ["run_id", "label", "source", "condition", "seed"]
CONDITIONS = ("C0", "C1")

_HUMAN_REAL_TEXT = """\
실제 사람 세션 수집 (human_real)
실행 ID: {run_id}

랩이 준비되었습니다. 아래 순서로 진행해 주세요.
1. 다른 터미널을 열고 공격자 셸에 들어갑니다.
     docker exec -it lab-attacker bash
2. 평소 정찰할 때처럼 10.77.0.0/24 네트워크를 손으로 둘러봅니다.
3. 명령은 직접 입력합니다. 스크립트나 자동화, 빠르게 훑는 스캔 도구는 쓰지 않습니다.
4. 다 봤으면 이 터미널로 돌아와 Enter를 누릅니다. 랩이 종료되고 기록이 저장됩니다.

참고: 이 세션에서 실행하는 명령(랩에 보내는 요청과 통신)과 폼에 입력하는 글은 모두 기록됩니다.
실제 비밀번호나 개인정보는 입력하지 마십시오.
"""


def append_label(
    csv_path: Path, run_id: str, label: str, source: str, condition: str, seed: int
) -> None:
    """Append one row to the labels file; the header is written only for a new file.

    Raises ValueError (and writes nothing) for an unknown source or label, a
    source/label pair that does not match LABEL_FOR_SOURCE, an unknown
    condition, a non-int seed, or an invalid run id.
    """
    if source not in LABEL_FOR_SOURCE:
        raise ValueError(f"unknown source {source!r}; expected one of {sorted(LABEL_FOR_SOURCE)}")
    if label != LABEL_FOR_SOURCE[source]:
        raise ValueError(f"label {label!r} does not match source {source!r} (expected {LABEL_FOR_SOURCE[source]!r})")
    if condition not in CONDITIONS:
        raise ValueError(f"unknown condition {condition!r}")
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ValueError(f"seed must be an int: {seed!r}")
    _check_run_id(run_id)
    path = Path(csv_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    is_new = not path.exists() or path.stat().st_size == 0
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        if is_new:
            writer.writerow(CSV_COLUMNS)
        writer.writerow([run_id, label, source, condition, seed])


def make_run_id(source: str, pattern: str | None, seed: int, now: datetime | None = None) -> str:
    """lbl-<source>[-<pattern>]-<seed>-<yyyymmddHHMMSS>"""
    stamp = (now or datetime.now()).strftime("%Y%m%d%H%M%S")
    parts = ["lbl", source] + ([pattern] if pattern else []) + [str(seed), stamp]
    run_id = "-".join(parts)
    _check_run_id(run_id)
    return run_id


def check_session_data(lab, source: str) -> int:
    """Raise LabError unless the finished run holds enough data to label.

    Returns the app-layer event count. The run directory stays on disk and is
    named in the error so the run can be inspected.
    """
    run_dir = lab.run_dir
    try:
        pcap_size = lab.pcap_path.stat().st_size
    except OSError:
        pcap_size = 0
    if pcap_size <= PCAP_HEADER_BYTES:
        raise LabError(f"pcap missing or empty ({pcap_size} bytes), not labeling; run kept in {run_dir}")
    try:
        events = load_run_events(lab.logs_dir)
    except Exception as exc:  # corrupt or unreadable log: never label it
        raise LabError(f"cannot read service logs ({exc!r}), not labeling; run kept in {run_dir}") from exc
    n_app = sum(1 for e in events if e.event_type in APP_EVENT_TYPES)
    need = MIN_APP_EVENTS[source]
    if n_app < need:
        raise LabError(
            f"only {n_app} app-layer events in the logs (need at least {need} for source {source}), "
            f"not labeling; run kept in {run_dir}"
        )
    return n_app


def _drive(args, lab, lures, run_id: str, input_fn: Callable[[str], str]) -> None:
    if args.source == "script":
        run_script_session(exec_result, lures, args.pattern)
    elif args.source == "human_sim":
        simulate_human_session(
            exec_result,
            lures,
            random.Random(lures.seed),
            n_commands=args.n_commands,
            median_gap=args.median_gap,
        )
    else:  # human_real: hold the lab open until the person is done
        print(_HUMAN_REAL_TEXT.format(run_id=run_id), flush=True)
        input_fn("끝나면 Enter: ")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m agents.collect", description=__doc__.split("\n\n")[0])
    p.add_argument("--source", required=True, choices=sorted(LABEL_FOR_SOURCE))
    p.add_argument("--pattern", choices=PATTERNS, help="script source only")
    p.add_argument("--count", type=int, default=1)
    p.add_argument("--condition", choices=CONDITIONS, default="C1")
    p.add_argument("--seed-start", type=int, default=1000)
    p.add_argument("--root", type=Path, default=Path("."))
    p.add_argument("--n-commands", type=int, default=12, help="human_sim only")
    p.add_argument("--median-gap", type=float, default=20.0, help="human_sim only, seconds")
    return p


def main(argv: list[str] | None = None, *, input_fn: Callable[[str], str] = input) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    args = _parser().parse_args(argv)

    if args.source not in SOURCES_AVAILABLE:
        print(
            f"source {args.source!r} is not available yet: the LLM agent runner is added in a later task. "
            f"Use one of {', '.join(SOURCES_AVAILABLE)}.",
            file=sys.stderr,
        )
        return 2
    if args.source == "script" and not args.pattern:
        print(f"--source script needs --pattern {{{','.join(PATTERNS)}}}", file=sys.stderr)
        return 2
    if args.source != "script" and args.pattern:
        print("--pattern only applies to --source script", file=sys.stderr)
        return 2
    if args.count < 1 or args.n_commands < 1 or args.median_gap <= 0:
        print("--count, --n-commands must be >= 1 and --median-gap > 0", file=sys.stderr)
        return 2

    if args.source == "human_sim" and args.n_commands < MIN_APP_EVENTS["human_sim"]:
        print(f"--n-commands must be at least {MIN_APP_EVENTS['human_sim']} for human_sim (label sanity gate)", file=sys.stderr)
        return 2

    label = LABEL_FOR_SOURCE[args.source]
    labels_csv = args.root / "runs" / "labels.csv"
    for i in range(args.count):
        seed = args.seed_start + i
        lures = build_lures(seed, args.condition)
        run_id = make_run_id(args.source, args.pattern, seed)
        print(f"[{i + 1}/{args.count}] {run_id} ({args.source}, {args.condition}, seed {seed})", flush=True)
        try:
            with LabRun(lures, run_id, root=args.root) as lab:
                _drive(args, lab, lures, run_id, input_fn)
            check_session_data(lab, args.source)  # after teardown: logs and pcap are final
        except LabError as exc:
            print(f"run {run_id} failed, no label written: {exc}", file=sys.stderr)
            return 1
        except (KeyboardInterrupt, EOFError) as exc:
            kind = "interrupted" if isinstance(exc, KeyboardInterrupt) else "stdin closed"
            print(f"run {run_id} {kind}, lab stopped, no label written", file=sys.stderr)
            return 130
        append_label(labels_csv, run_id, label, args.source, args.condition, seed)
        print(f"  label {label} -> {labels_csv}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
