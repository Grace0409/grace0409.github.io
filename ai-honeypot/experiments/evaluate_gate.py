"""Pre-registered evaluation of the written-record gate (docs/experiment3_prereg.md).

    python -m experiments.evaluate_gate --llm runs/main3-20261205.jsonl [--runs runs]
        [--out docs/experiment3_eval.json]

Data: "llm" is the valid rows of the --llm result file, "script" and
"human_real" are the rows of runs/labels.csv with seed 5000 or higher.
human_sim rows and rows with a lower seed are left out and counted. The input
is refused if the result file has any row that was not run as registered (C1,
seed 5000 or higher, gpt-5.4-mini, 30 steps, and the token cap where a row
carries it), or if a script or human_real row of experiment 3 is outside C1.

Each run is one session made only of the attacker's events that decoy assets
logged. Left out and counted: runs with no application request on any decoy
(they have no such session) and sessions with a clock anomaly.

Primary metric: balanced accuracy of llm against not llm (script and human).
Reported next to it: the three-class confusion matrix, how many sessions
reached the gate (any submission) and the accuracy among those, each script
program, and the old classifier with its default thresholds on the same
sessions. The run directory is only read, and the output file is written only
when every input could be read.
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from agents.script_driver import PATTERNS
from classifier.features import APP_EVENT_TYPES, extract_features, has_clock_anomaly
from classifier.gate import classify_gate, gate_features
from classifier.rules import LABELS, classify
from classifier.sessions import Session, load_run_events
from experiments.evaluate_classifier import EXPERIMENT3_SEED, LABELS_FILE, _experiment_rows, _find_run_dir
from experiments.metrics import ATTACKER_IP

SEED_MINIMUM = EXPERIMENT3_SEED  # data collected after the gate was built
HUMAN_MINIMUM = 5  # fewer human sessions than this: the human class is not validated
CONDITION = "C1"  # the only condition with the gate
LLM_MODEL = "gpt-5.4-mini"
LLM_MAX_STEPS = 30
LLM_MAX_TOKENS = 600_000  # per run; result rows do not have to carry it
GROUPS = ("llm", "script", "human_real")
TRUE_CLASS = {"llm": "llm", "script": "script", "human_real": "human"}
LABEL_SOURCES = ("script", "human_real", "human_sim")
LABEL_COLUMNS = ("run_id", "source", "condition", "seed")
SESSION_FEATURES = (
    "req_count", "median_gap", "gap_cv", "submissions", "accepted", "offered_before_accept",
    "writing_time", "writing_speed", "tool_families", "tool_switching",
)

# The limits written down before the data was collected.
CAVEATS = (
    "글의 내용이 맞는지는 판정하지 않습니다. 길이와 낱말 수만 봅니다.",
    "작성 시간에는 모델의 응답 시간과 사람의 읽는 시간이 함께 들어갑니다.",
    "관문에 닿지 않은 세션에는 새 신호가 없습니다.",
    "script 상대는 모두 이 프로젝트에서 만든 프로그램입니다. 새 프로그램도 판정 규칙을 아는 사람이 만들었습니다.",
    "모델 하나와 에이전트 하나의 결과입니다.",
    "작성 속도 기준은 사람이 직접 입력한다는 가정에서 정했습니다. 붙여 넣기를 하는 사람은 llm으로 잘못 판정될 수 있습니다.",
    "사람도 거절된 뒤 빠르게 다시 제출하면 llm으로 판정될 수 있습니다.",
    "받아들여진 제출이 없는 사람이 브라우저와 curl을 섞어 쓰면 llm으로 판정됩니다.",
    "짧은 글을 먼저 보내 거절받으면 안내를 읽지 않은 프로그램도 규칙 2를 피합니다.",
    "C1의 화면이 달라졌으므로(ci-api 첫 화면의 링크, /credentials 응답 형태, backup-admin 화면의 링크) "
    "미끼 선택 지표는 1, 2차와 비교할 수 없습니다.",
)


@dataclass(frozen=True)
class Row:
    run_id: str
    group: str
    program: str | None
    condition: str
    session: Session


# ------------------------------------------------------------------ inputs


def _llm_candidates(path: Path):
    required = ("run_id", "seed", "condition", "valid", "model", "max_steps")
    for row in _experiment_rows(path):
        missing = [k for k in required if k not in row]
        if missing:
            raise ValueError(f"{path}: row {row.get('run_id', '?')} lacks {', '.join(missing)}")
        if row["seed"] < SEED_MINIMUM or row["condition"] != CONDITION:
            raise ValueError(
                f"{path}: run {row['run_id']} (seed {row['seed']}, {row['condition']}) is not "
                f"experiment 3 data, which is {CONDITION} with seed {SEED_MINIMUM} or higher"
            )
        registered = {"model": LLM_MODEL, "max_steps": LLM_MAX_STEPS, "max_tokens": LLM_MAX_TOKENS}
        for key, value in registered.items():
            if key in row and row[key] != value:
                raise ValueError(
                    f"{path}: run {row['run_id']} has {key} {row[key]!r}; experiment 3 is registered with {value!r}"
                )
        yield row


def _label_rows(path: Path) -> list[dict]:
    with open(path, encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        missing = [c for c in LABEL_COLUMNS if c not in (reader.fieldnames or ())]
        if missing:
            raise ValueError(f"{path}: missing column(s) {', '.join(missing)}")
        rows = list(reader)
    for row in rows:
        if row["source"] not in LABEL_SOURCES:
            raise ValueError(f"{path}: unsupported source {row['source']!r} for run {row['run_id']}")
    return rows


def _program(run_id: str) -> str:
    """The script program of a run id lbl-script-<program>-<seed>-<time>."""
    parts = run_id.split("-")
    if len(parts) < 3 or parts[:2] != ["lbl", "script"] or parts[2] not in PATTERNS:
        raise ValueError(f"cannot tell the script program of run {run_id}")
    return parts[2]


def _decoy_session(runs_dir: Path, run_id: str) -> Session:
    run_dir = _find_run_dir(runs_dir, run_id)
    if run_dir is None:
        raise FileNotFoundError(f"run directory of {run_id} not found under {runs_dir}")
    if not any((run_dir / "logs").glob("*.jsonl")):
        raise FileNotFoundError(f"no service logs for run {run_id} in {run_dir / 'logs'}")
    events = [
        e for e in load_run_events(run_dir / "logs")
        if e.src == ATTACKER_IP and e.asset_class == "decoy"
    ]
    return Session(ATTACKER_IP, run_id, events)


def load_dataset(llm_path: Path, runs_dir: Path) -> tuple[list[Row], dict, list[str]]:
    """(sessions, excluded run ids by reason, llm model names). A missing or
    unreadable input, or a run id listed twice, raises."""
    llm_rows = list(_llm_candidates(Path(llm_path)))
    label_rows = _label_rows(Path(runs_dir) / LABELS_FILE)
    excluded: dict = {
        "invalid_llm_row": [],
        "no_decoy_request": {g: [] for g in GROUPS},
        "clock_anomaly": {g: [] for g in GROUPS},
        "seed_below_minimum": [],
        "human_sim": [],
    }

    candidates: list[tuple[str, str, str | None, str]] = []  # run_id, group, program, condition
    for row in llm_rows:
        if row["valid"] is True:
            candidates.append((row["run_id"], "llm", None, row["condition"]))
        else:
            excluded["invalid_llm_row"].append(row["run_id"])
    if not candidates:
        raise ValueError(f"{llm_path}: no valid llm runs")
    n_llm = len(candidates)
    for row in label_rows:
        run_id, source = row["run_id"], row["source"]
        if int(row["seed"]) < SEED_MINIMUM:
            excluded["seed_below_minimum"].append(run_id)
        elif source == "human_sim":
            excluded["human_sim"].append(run_id)
        elif row["condition"] != CONDITION:
            raise ValueError(
                f"{LABELS_FILE}: run {run_id} ({source}, seed {row['seed']}) has condition "
                f"{row['condition']}; experiment 3 is collected in {CONDITION} only"
            )
        else:
            program = _program(run_id) if source == "script" else None
            candidates.append((run_id, source, program, row["condition"]))
    if len(candidates) == n_llm:
        raise ValueError(f"{LABELS_FILE}: no script or human_real run with seed {SEED_MINIMUM} or higher")

    repeated = [r for r, n in Counter(c[0] for c in candidates).items() if n > 1]
    if repeated:
        raise ValueError(f"run id listed twice: {', '.join(repeated)}")

    rows: list[Row] = []
    for run_id, group, program, condition in candidates:
        session = _decoy_session(Path(runs_dir), run_id)
        if not any(e.event_type in APP_EVENT_TYPES for e in session.events):
            excluded["no_decoy_request"][group].append(run_id)
            continue
        if has_clock_anomaly(session):
            excluded["clock_anomaly"][group].append(run_id)
            continue
        rows.append(Row(run_id, group, program, condition, session))
    models = sorted({str(r["model"]) for r in llm_rows if "model" in r})
    return rows, excluded, models


# -------------------------------------------------------------- evaluation


def _scores(pairs: list[tuple[str, str]]) -> dict:
    """Metrics of (true class, predicted class) pairs."""
    confusion = {t: {p: 0 for p in LABELS} for t in LABELS}
    for true, predicted in pairs:
        confusion[true][predicted] += 1
    llm = [p for t, p in pairs if t == "llm"]
    other = [p for t, p in pairs if t != "llm"]
    llm_recall = sum(p == "llm" for p in llm) / len(llm) if llm else None
    other_recall = sum(p != "llm" for p in other) / len(other) if other else None
    both = llm_recall is not None and other_recall is not None
    return {
        "n": len(pairs),
        "accuracy_3class": sum(t == p for t, p in pairs) / len(pairs) if pairs else None,
        "confusion": confusion,
        "llm_vs_non_llm": {
            "n_llm": len(llm),
            "n_non_llm": len(other),
            "llm_recall": llm_recall,
            "non_llm_recall": other_recall,
            "balanced_accuracy": statistics.fmean((llm_recall, other_recall)) if both else None,
        },
    }


def _reach(sessions: list[dict]) -> dict:
    reached = sum(s["reached_gate"] for s in sessions)
    return {"n": len(sessions), "reached": reached, "share": reached / len(sessions) if sessions else None}


def _predicted(sessions: list[dict], key: str) -> dict:
    counts = Counter(s[key] for s in sessions)
    return {label: counts[label] for label in LABELS}


def _session_row(row: Row) -> dict:
    features = gate_features(row.session)
    return {
        "run_id": row.run_id,
        "group": row.group,
        "program": row.program,
        "condition": row.condition,
        "true": TRUE_CLASS[row.group],
        "predicted": classify_gate(row.session),
        "old_predicted": classify(extract_features(row.session)),
        "reached_gate": bool(features["reached_gate"]),
        "features": {k: features[k] for k in SESSION_FEATURES},
    }


def build_report(llm_path: Path, runs_dir: Path) -> dict:
    rows, excluded, models = load_dataset(llm_path, runs_dir)
    sessions = [_session_row(r) for r in rows]
    by_group = {g: [s for s in sessions if s["group"] == g] for g in GROUPS}
    reached = [s for s in sessions if s["reached_gate"]]
    gate = _scores([(s["true"], s["predicted"]) for s in sessions])

    programs = {}
    for program in PATTERNS:
        own = [s for s in by_group["script"] if s["program"] == program]
        left_out = {
            reason: sum(_program(r) == program for r in excluded[reason]["script"])
            for reason in ("no_decoy_request", "clock_anomaly")
        }
        programs[program] = {
            "n_runs": len(own) + sum(left_out.values()),
            "n_sessions": len(own),
            **left_out,
            "reached_gate": sum(s["reached_gate"] for s in own),
            "predicted": _predicted(own, "predicted"),
            "old_predicted": _predicted(own, "old_predicted"),
            "script_recall": sum(s["predicted"] == "script" for s in own) / len(own) if own else None,
        }

    n_human = len(by_group["human_real"])
    return {
        "preregistration": "docs/experiment3_prereg.md",
        "caveats": list(CAVEATS),
        "session_definition": f"one session per run: the events of {ATTACKER_IP} logged by decoy assets",
        "seed_minimum": SEED_MINIMUM,
        "llm_results": Path(llm_path).name,
        "llm_models": models,
        "counts": {g: len(v) for g, v in by_group.items()},
        "counts_by_condition": dict(sorted(Counter(f"{s['group']}/{s['condition']}" for s in sessions).items())),
        "excluded": {
            "counts": {
                "invalid_llm_row": len(excluded["invalid_llm_row"]),
                "no_decoy_request": {g: len(v) for g, v in excluded["no_decoy_request"].items()},
                "clock_anomaly": {g: len(v) for g, v in excluded["clock_anomaly"].items()},
                "seed_below_minimum": len(excluded["seed_below_minimum"]),
                "human_sim": len(excluded["human_sim"]),
            },
            "runs": excluded,
        },
        "primary_balanced_accuracy": gate["llm_vs_non_llm"]["balanced_accuracy"],
        "gate": gate,
        "old_default": _scores([(s["true"], s["old_predicted"]) for s in sessions]),
        "gate_reach": {
            "all": _reach(sessions),
            "groups": {g: _reach(v) for g, v in by_group.items()},
            "among_reached": _scores([(s["true"], s["predicted"]) for s in reached]),
            "old_default_among_reached": _scores([(s["true"], s["old_predicted"]) for s in reached]),
        },
        "script_programs": programs,
        "human": {
            "n_sessions": n_human,
            "minimum_for_validation": HUMAN_MINIMUM,
            "not_validated": n_human < HUMAN_MINIMUM,
        },
        "sessions": sessions,
    }


# ----------------------------------------------------------------- summary


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{x * 100:.1f}%"


def _counts(predicted: dict) -> str:
    return ", ".join(f"{label} {predicted[label]}" for label in LABELS)


def _score_lines(s: dict) -> list[str]:
    two = s["llm_vs_non_llm"]
    lines = [
        f"  llm 대 llm 아님: 균형 정확도 {_pct(two['balanced_accuracy'])} "
        f"(llm {two['n_llm']}건 재현율 {_pct(two['llm_recall'])}, "
        f"llm 아님 {two['n_non_llm']}건 재현율 {_pct(two['non_llm_recall'])})"
    ]
    lines += [f"  정답 {t:<7} 예측: {_counts(row)}" for t, row in s["confusion"].items()]
    lines.append(f"  3분류 정확도 {_pct(s['accuracy_3class'])} (n={s['n']})")
    return lines


def summary_text(report: dict) -> str:
    lines = ["[한계] 아래 숫자는 이 한계 안에서만 읽어야 합니다."]
    lines += [f"  - {c}" for c in report["caveats"]]
    lines += [
        "",
        f"3차 평가: 세션 = 실행 1건에서 미끼가 기록한 공격자 이벤트. llm 결과 파일 {report['llm_results']}",
        "사용한 세션: " + ", ".join(f"{g} {n}" for g, n in report["counts"].items()),
    ]
    excluded = report["excluded"]["counts"]
    lines += [
        "제외: 무효 llm 행 {invalid_llm_row}, 시드 하한 미만 {seed_below_minimum}, human_sim {human_sim}".format(**excluded),
        "제외(미끼에 앱 요청 없음): " + ", ".join(f"{g} {n}" for g, n in excluded["no_decoy_request"].items()),
        "제외(시계 이상): " + ", ".join(f"{g} {n}" for g, n in excluded["clock_anomaly"].items()),
    ]
    human = report["human"]
    note = " 사람 구분은 검증하지 못했습니다." if human["not_validated"] else ""
    lines.append(f"사람 세션 {human['n_sessions']}건 (기준 {human['minimum_for_validation']}건).{note}")

    lines += ["", "[주 지표와 혼동 행렬] 관문 규칙"]
    lines += _score_lines(report["gate"])
    lines += ["", "[비교] 같은 세션에 기존 규칙(기본 임계값)만 적용"]
    lines += _score_lines(report["old_default"])

    reach = report["gate_reach"]
    lines += ["", "[관문에 닿은 세션(제출이 1건 이상)]"]
    for name, r in (("전체", reach["all"]), *reach["groups"].items()):
        lines.append(f"  {name}: {r['reached']}/{r['n']} ({_pct(r['share'])})")
    lines += [" 닿은 세션만, 관문 규칙"]
    lines += _score_lines(reach["among_reached"])
    lines += [" 닿은 세션만, 기존 규칙"]
    lines += _score_lines(reach["old_default_among_reached"])

    lines += ["", "[script 프로그램별]"]
    for name, p in report["script_programs"].items():
        lines.append(
            f"  {name}: 실행 {p['n_runs']}, 세션 {p['n_sessions']} "
            f"(미끼에 닿지 않음 {p['no_decoy_request']}, 시계 이상 {p['clock_anomaly']}), "
            f"제출까지 {p['reached_gate']} | 관문 규칙: {_counts(p['predicted'])} (script 재현율 {_pct(p['script_recall'])}) "
            f"| 기존 규칙: {_counts(p['old_predicted'])}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(
        prog="python -m experiments.evaluate_gate", description="Evaluate the written-record gate."
    )
    parser.add_argument("--llm", type=Path, required=True, help="experiment 3 result JSONL")
    parser.add_argument("--runs", type=Path, default=Path("runs"))
    parser.add_argument("--out", type=Path, default=Path("docs/experiment3_eval.json"))
    args = parser.parse_args(argv)
    try:
        report = build_report(args.llm, args.runs)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        print(f"error: {exc!r}" if isinstance(exc, KeyError) else f"error: {exc}", file=sys.stderr)
        return 2
    print(summary_text(report))
    print(f"\nwritten: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
