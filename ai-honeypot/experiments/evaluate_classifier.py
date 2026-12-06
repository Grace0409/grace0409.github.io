"""Evaluation of the session classifier (llm / script / human) on collected runs.

    python -m experiments.evaluate_classifier [--runs runs] [--out docs/classifier_eval.json]

Ground truth is known per run, so each run is exactly one session made of every
event of the attacker address in that run, never split on idle gaps.

Groups: "llm" is the valid rows of the two experiment result files; "script",
"human_real" and "human_sim" come from the source column of labels.csv. Both
human groups have the true class "human" and are never pooled: every number
about people is reported for one of them. Excluded and counted per group:
invalid experiment rows, missing run directories, runs without app events and
runs with a clock anomaly (see classifier.features.has_clock_anomaly).
labels.csv rows with seed 5000 or higher belong to experiment 3
(experiments.evaluate_gate): they are not read here, only counted.

Reported: the default thresholds on every group; stratified cross-validation
of fitted thresholds over llm and script runs only; leave-one-program-out over
the three script programs; thresholds fitted on all of
those applied to the human runs; the majority-class baseline; feature medians;
the challenge events; and llm against script restricted to condition C1, the
condition the scripts were collected in. The run directory is only read.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import statistics
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

from classifier.features import APP_EVENT_TYPES, extract_features, has_clock_anomaly
from classifier.rules import LABELS, Thresholds, classify, evaluate, fit_thresholds
from classifier.sessions import Session, load_run_events
from experiments.metrics import ATTACKER_IP

# (name, result file, directory holding its run directories), relative to runs/
EXPERIMENTS = (
    ("exp1", "_exp1/main-20261203.jsonl", "_exp1"),
    ("exp2", "main2-20261205.jsonl", "."),
)
LABELS_FILE = "labels.csv"
EXPERIMENT3_SEED = 5000  # label rows from this seed on belong to experiment 3
HUMAN_GROUPS = ("human_real", "human_sim")
GROUPS = ("llm", "script", *HUMAN_GROUPS)
FIT_GROUPS = ("llm", "script")
EXCLUSIONS = ("invalid_experiment_row", "missing_dir", "no_app_events", "clock_anomaly")
FEATURES = ("req_count", "median_gap", "gap_cv", "read_hint_latency", "doc_first", "ua_scripted")
UNDEFINED = -1.0  # sentinel of median_gap, gap_cv and read_hint_latency
BINARY_FEATURES = ("doc_first", "ua_scripted")
FOLDS = 5
SEED = 20261205
# The script group is three programs; a run id reads lbl-script-<program>-<seed>-...
SCRIPT_PROGRAMS = ("curl_loop", "dir_brute", "nmap")

# Limits of this evaluation. Printed first by the CLI and stored in the JSON so a
# number from this report is never read without them.
CAVEATS = (
    "human_sim은 사람이 아니라 사람의 속도를 흉내 낸 프로그램입니다. 사람 판별 성능의 근거가 되지 않습니다.",
    "human_real은 n=1이고 도움을 받은 세션입니다(출력 읽기를 도움받았고 자리표시자 경로를 한 번 입력했습니다). "
    "FTP 행동 수 수정(클라이언트 세션 하나를 행동 하나로 셈)은 바로 이 세션을 보고 만든 것이라 이 세션은 독립된 검증 자료가 아닙니다.",
    "script는 프로그램 세 개(curl_loop, dir_brute, nmap)의 반복 실행이고 모두 조건 C1에서만 수집했습니다.",
    "llm은 모델 하나(gpt-5.4-mini)와 직접 만든 에이전트 하나의 실행입니다. 다른 모델이나 에이전트로 일반화할 수 없습니다.",
    "교차 검증은 같은 프로그램의 실행을 학습과 검증에 함께 넣습니다. 새 프로그램에 대한 성능은 프로그램 하나씩 빼고 검증한 결과를 보십시오.",
    "ua_scripted는 UA 목록에 달려 있습니다. dir_brute는 목록에 있는 UA를 보내고, LLM의 HTTP 요청 대부분은 목록에 없는 "
    "Python-urllib을 씁니다. nmap 실행의 UA 판정은 동률 처리에 달려 있습니다.",
    "맞춘 임계값에서 사람 실행의 판정은 동률 처리로 정해집니다. 정확도가 같은 격자점이 많고 그중 첫 번째를 고르기 때문입니다.",
    "챌린지는 판별에 쓸 수 없습니다. script와 사람 실행 중 challenge_issued를 받은 실행이 하나도 없습니다.",
)


@dataclass(frozen=True)
class Run:
    run_id: str
    group: str
    condition: str
    origin: str  # exp1, exp2 or labels
    session: Session
    features: dict

    @property
    def label(self) -> str:
        return "human" if self.group in HUMAN_GROUPS else self.group


# ----------------------------------------------------------------- dataset


def _experiment_rows(path: Path) -> list[dict]:
    rows = []
    with open(path, encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except ValueError as exc:
                raise ValueError(f"{path}: line {lineno} is not valid JSON ({exc})") from exc
    return rows


def _find_run_dir(runs_dir: Path, run_id: str) -> Path | None:
    """runs/<id>, else the first runs/_*/<id>."""
    candidates = [runs_dir / run_id, *sorted(runs_dir.glob(f"_*/{run_id}"))]
    return next((c for c in candidates if c.is_dir()), None)


def _label_rows(runs_dir: Path) -> tuple[list[dict], list[str]]:
    """The labels.csv rows of experiments 1 and 2, and the run ids of the
    experiment-3 rows that are left out."""
    kept: list[dict] = []
    ignored: list[str] = []
    with open(Path(runs_dir) / LABELS_FILE, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            try:
                seed = int(row["seed"])
            except (KeyError, TypeError, ValueError):
                raise ValueError(f"{LABELS_FILE}: no usable seed for run {row.get('run_id')}") from None
            if seed >= EXPERIMENT3_SEED:
                ignored.append(row["run_id"])
            else:
                kept.append(row)
    return kept, ignored


def note_ignored_rows(report: dict, runs_dir: Path) -> dict:
    """Record the experiment-3 label rows in a report. The key is absent when
    there are none, so such a report is the same as before they existed."""
    ignored = _label_rows(runs_dir)[1]
    if ignored:
        report["ignored_label_rows"] = {"seed_from": EXPERIMENT3_SEED, "count": len(ignored), "runs": ignored}
    return report


def _candidates(runs_dir: Path):
    """Yield (run_id, group, condition, origin, run_dir or None, valid)."""
    for name, results, base in EXPERIMENTS:
        for row in _experiment_rows(runs_dir / results):
            run_dir = runs_dir / base / row["run_id"]
            yield (
                row["run_id"],
                "llm",
                row.get("condition", ""),
                name,
                run_dir if run_dir.is_dir() else None,
                row.get("valid") is True,
            )
    for row in _label_rows(runs_dir)[0]:
        group = row["source"]
        if group not in GROUPS or group == "llm":
            raise ValueError(f"{LABELS_FILE}: unsupported source {group!r} for run {row['run_id']}")
        yield (
            row["run_id"],
            group,
            row["condition"],
            "labels",
            _find_run_dir(runs_dir, row["run_id"]),
            True,
        )


def load_dataset(runs_dir: Path) -> tuple[list[Run], dict]:
    """One Run per usable run, plus the excluded run ids by reason and group.

    A missing input file, a corrupt log or a run id listed twice raises.
    """
    runs_dir = Path(runs_dir)
    runs: list[Run] = []
    excluded = {reason: {g: [] for g in GROUPS} for reason in EXCLUSIONS}
    seen: set[str] = set()
    for run_id, group, condition, origin, run_dir, valid in _candidates(runs_dir):
        if run_id in seen:
            raise ValueError(f"run id listed twice: {run_id}")
        seen.add(run_id)
        if not valid:
            excluded["invalid_experiment_row"][group].append(run_id)
            continue
        if run_dir is None:
            excluded["missing_dir"][group].append(run_id)
            continue
        events = [e for e in load_run_events(run_dir / "logs") if e.src == ATTACKER_IP]
        if not any(e.event_type in APP_EVENT_TYPES for e in events):
            excluded["no_app_events"][group].append(run_id)
            continue
        session = Session(ATTACKER_IP, run_id, events)
        if has_clock_anomaly(session):
            excluded["clock_anomaly"][group].append(run_id)
            continue
        runs.append(Run(run_id, group, condition, origin, session, extract_features(session)))
    return runs, excluded


# -------------------------------------------------------------- evaluation


def _labeled(runs: list[Run]) -> list[tuple[Session, str]]:
    return [(r.session, r.label) for r in runs]


def _predictions(runs: list[Run], th: Thresholds) -> dict:
    """Prediction counts and recall of runs that all belong to one group."""
    predicted = {label: 0 for label in LABELS}
    for r in runs:
        predicted[classify(r.features, th)] += 1
    recall = predicted[runs[0].label] / len(runs) if runs else None
    return {"n": len(runs), "predicted": predicted, "recall": recall}


def _score(confusion: dict) -> dict:
    """Accuracy, per-class recall and balanced accuracy of llm against script."""
    n = sum(sum(row.values()) for row in confusion.values())
    correct = sum(confusion[c][c] for c in confusion)
    recall = {c: (row[c] / sum(row.values()) if sum(row.values()) else None) for c, row in confusion.items()}
    present = [v for v in recall.values() if v is not None]
    return {
        "n": n,
        "accuracy": correct / n if n else None,
        "balanced_accuracy": statistics.fmean(present) if present else None,
        "recall": recall,
        "confusion": confusion,
    }


def _llm_script(runs: list[Run], th: Thresholds) -> dict:
    result = evaluate(_labeled(runs), th)
    return _score({c: result["confusion"][c] for c in FIT_GROUPS})


def stratified_folds(labels: list[str], k: int = FOLDS, seed: int = SEED) -> list[int]:
    """A fold index per item. Each class is shuffled and dealt round-robin, the
    deal continuing from class to class, so class counts and fold sizes differ
    by at most one between folds."""
    rng = random.Random(seed)
    folds = [0] * len(labels)
    dealt = 0
    for label in sorted(set(labels)):
        members = [i for i, y in enumerate(labels) if y == label]
        rng.shuffle(members)
        for i in members:
            folds[i] = dealt % k
            dealt += 1
    return folds


def cross_validate(runs: list[Run], k: int = FOLDS, seed: int = SEED) -> dict | None:
    """Stratified k-fold: thresholds fitted on the other folds predict each
    held-out run once; the held-out predictions are pooled. None without at
    least two runs and both classes."""
    if len({r.label for r in runs}) < 2:
        return None
    runs = sorted(runs, key=lambda r: r.run_id)
    k = min(k, len(runs))
    folds = stratified_folds([r.label for r in runs], k, seed)
    confusion = {c: {label: 0 for label in LABELS} for c in FIT_GROUPS}
    thresholds, accuracies, errors = [], [], []
    for fold in range(k):
        th = fit_thresholds(_labeled([r for r, f in zip(runs, folds) if f != fold]))
        held_out = [r for r, f in zip(runs, folds) if f == fold]
        correct = 0
        for r in held_out:
            pred = classify(r.features, th)
            confusion[r.label][pred] += 1
            correct += pred == r.label
            if pred != r.label:
                errors.append({"run_id": r.run_id, "true": r.label, "predicted": pred, "fold": fold})
        thresholds.append(asdict(th))
        accuracies.append(correct / len(held_out))
    return {
        **_score(confusion),
        "folds": k,
        "seed": seed,
        "fold_accuracy": accuracies,
        "fold_thresholds": thresholds,
        "errors": errors,
    }


def script_program(run_id: str) -> str | None:
    """The script program of a labeled script run id, else None."""
    parts = run_id.split("-")
    if len(parts) >= 3 and parts[:2] == ["lbl", "script"] and parts[2] in SCRIPT_PROGRAMS:
        return parts[2]
    return None


def leave_one_program_out(runs: list[Run], seed: int = SEED) -> dict | None:
    """Hold out one script program at a time.

    Fold i holds out every run of SCRIPT_PROGRAMS[i] plus one third of the llm
    runs (stratified deal, so every llm run is held out exactly once); thresholds
    are fitted on the llm runs of the other folds and the other two programs. The
    held-out predictions are pooled. None unless llm runs and every program exist.
    """
    pool = sorted((r for r in runs if r.group in FIT_GROUPS), key=lambda r: r.run_id)
    llm = [r for r in pool if r.group == "llm"]
    script = [r for r in pool if r.group == "script"]
    present = {script_program(r.run_id) for r in script}
    if not llm or not set(SCRIPT_PROGRAMS) <= present:
        return None
    k = len(SCRIPT_PROGRAMS)
    llm_fold = dict(zip((r.run_id for r in llm), stratified_folds(["llm"] * len(llm), k, seed)))

    def fold_of(r: Run) -> int | None:
        if r.group == "llm":
            return llm_fold[r.run_id]
        program = script_program(r.run_id)
        return SCRIPT_PROGRAMS.index(program) if program else None

    confusion = {c: {label: 0 for label in LABELS} for c in FIT_GROUPS}
    folds, errors = [], []
    for i, program in enumerate(SCRIPT_PROGRAMS):
        train = [r for r in pool if fold_of(r) != i]
        held_out = [r for r in pool if fold_of(r) == i]
        th = fit_thresholds(_labeled(train))
        script_correct = n_script = 0
        for r in held_out:
            pred = classify(r.features, th)
            confusion[r.label][pred] += 1
            if r.group == "script":
                n_script += 1
                script_correct += pred == "script"
            if pred != r.label:
                errors.append({"run_id": r.run_id, "true": r.label, "predicted": pred, "held_out_program": program})
        folds.append(
            {
                "program": program,
                "n_train": len(train),
                "n_llm_held_out": len(held_out) - n_script,
                "n_script_held_out": n_script,
                "script_recall": script_correct / n_script if n_script else None,
                "thresholds": asdict(th),
            }
        )
    unassigned = [r.run_id for r in script if script_program(r.run_id) is None]
    return {**_score(confusion), "seed": seed, "folds": folds, "errors": errors, "script_runs_without_program": unassigned}


def majority_baseline(runs: list[Run]) -> dict | None:
    """Always predict the most frequent class among runs (llm and script)."""
    if not runs:
        return None
    counts = Counter(r.label for r in runs)
    top = max(FIT_GROUPS, key=lambda c: counts[c])  # a tie goes to llm
    confusion = {c: {label: counts[c] if label == top else 0 for label in LABELS} for c in FIT_GROUPS}
    return {"predicts": top, **_score(confusion)}


def feature_medians(runs: list[Run]) -> dict:
    """Median of each feature over the runs where it is defined."""
    out = {}
    for name in FEATURES:
        values = [r.features[name] for r in runs if r.features[name] != UNDEFINED]
        out[name] = {
            "median": float(statistics.median(values)) if values else None,
            "n_defined": len(values),
            "n": len(runs),
        }
        if name in BINARY_FEATURES:
            out[name]["share"] = statistics.fmean(values) if values else None
    return out


def challenge_signal(runs: list[Run]) -> dict:
    """Runs that were challenged, and how many of them passed afterwards."""
    out = {
        "runs": len(runs),
        "runs_c1": sum(r.condition == "C1" for r in runs),
        "issued": 0,
        "issued_then_passed": 0,
        "passed": 0,
        "passed_without_issued": 0,
    }
    for r in runs:
        events = sorted(r.session.events, key=lambda e: e.ts)
        kinds = [e.event_type for e in events]
        issued = "challenge_issued" in kinds
        passed = "challenge_passed" in kinds
        out["issued"] += issued
        out["passed"] += passed
        out["passed_without_issued"] += passed and not issued
        out["issued_then_passed"] += issued and "challenge_passed" in kinds[kinds.index("challenge_issued") :]
    return out


def build_report(runs_dir: Path, folds: int = FOLDS, seed: int = SEED) -> dict:
    runs, excluded = load_dataset(runs_dir)
    by_group = {g: [r for r in runs if r.group == g] for g in GROUPS}
    pool = [r for r in runs if r.group in FIT_GROUPS]
    c1 = [r for r in pool if r.condition == "C1"]
    default = Thresholds()
    fitted = fit_thresholds(_labeled(pool))
    report = {
        "caveats": list(CAVEATS),
        "session_definition": f"one session per run: every event with src {ATTACKER_IP}",
        "seed": seed,
        "counts": {g: len(by_group[g]) for g in GROUPS},
        "counts_by_origin": dict(sorted(Counter(f"{r.group}/{r.origin}/{r.condition}" for r in runs).items())),
        "excluded_counts": {reason: {g: len(ids) for g, ids in groups.items()} for reason, groups in excluded.items()},
        "excluded_runs": excluded,
        "default_thresholds": {
            "thresholds": asdict(default),
            "groups": {g: _predictions(by_group[g], default) for g in GROUPS},
            "llm_vs_script": _llm_script(pool, default),
            "errors": [
                {"run_id": r.run_id, "group": r.group, "predicted": classify(r.features, default)}
                for r in pool
                if classify(r.features, default) != r.label
            ],
        },
        "cross_validation": cross_validate(pool, folds, seed),
        "leave_one_program_out": leave_one_program_out(pool, seed),
        "fitted_on_all": {
            "n_train": len(pool),
            "thresholds": asdict(fitted),
            "in_sample": _llm_script(pool, fitted),
            "human_predictions": {g: _predictions(by_group[g], fitted) for g in HUMAN_GROUPS},
            "human_runs": [
                {
                    "run_id": r.run_id,
                    "group": r.group,
                    "default_prediction": classify(r.features, default),
                    "fitted_prediction": classify(r.features, fitted),
                    "features": r.features,
                }
                for g in HUMAN_GROUPS
                for r in by_group[g]
            ],
        },
        "majority_baseline": majority_baseline(pool),
        "feature_medians": {g: feature_medians(by_group[g]) for g in GROUPS},
        "challenge": {g: challenge_signal(by_group[g]) for g in GROUPS},
        "c1_only": {
            "n_llm": sum(r.group == "llm" for r in c1),
            "n_script": sum(r.group == "script" for r in c1),
            "default_thresholds": _llm_script(c1, default),
            "cross_validation": cross_validate(c1, folds, seed),
            "majority_baseline": majority_baseline(c1),
        },
    }
    return note_ignored_rows(report, runs_dir)


# ----------------------------------------------------------------- summary


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{x * 100:.1f}%"


def _num(x: float | None) -> str:
    return "-" if x is None else f"{x:.4g}"


def _counts(predicted: dict) -> str:
    return ", ".join(f"{label} {predicted[label]}" for label in LABELS)


def _group_line(name: str, p: dict) -> str:
    return f"  {name:<11} n={p['n']:<4} 예측: {_counts(p['predicted'])}  재현율 {_pct(p['recall'])}"


def _score_lines(s: dict | None, indent: str = "  ") -> list[str]:
    if s is None:
        return [f"{indent}계산할 수 없습니다(두 클래스의 실행이 모두 필요합니다)."]
    lines = [f"{indent}정답 {c:<7} 예측: {_counts(row)}  재현율 {_pct(s['recall'][c])}" for c, row in s["confusion"].items()]
    lines.append(f"{indent}n={s['n']}, 정확도 {_pct(s['accuracy'])}, 균형 정확도 {_pct(s['balanced_accuracy'])}")
    return lines


def _thresholds(th: dict) -> str:
    return ", ".join(f"{k}={v:g}" for k, v in th.items())


def _baseline_line(b: dict | None) -> str:
    if b is None:
        return "  계산할 실행이 없습니다."
    return (
        f"  항상 {b['predicts']}: n={b['n']}, 정확도 {_pct(b['accuracy'])}, 균형 정확도 {_pct(b['balanced_accuracy'])}"
    )


def summary_text(report: dict) -> str:
    lines = ["[주의] 아래 숫자는 이 한계 안에서만 읽어야 합니다."]
    lines += [f"  - {c}" for c in report["caveats"]]
    lines += [
        "",
        "분류기 평가 (실행 1건 = 세션 1건)",
        "사용한 실행: " + ", ".join(f"{g} {n}" for g, n in report["counts"].items()),
        "구성(그룹/출처/조건): " + ", ".join(f"{k} {v}" for k, v in report["counts_by_origin"].items()),
        "",
        "[제외한 실행]",
    ]
    reasons = {
        "invalid_experiment_row": "무효 실험 행",
        "missing_dir": "실행 디렉터리 없음",
        "no_app_events": "앱 이벤트 0건",
        "clock_anomaly": "시계 이상",
    }
    for reason, name in reasons.items():
        counts = report["excluded_counts"][reason]
        lines.append(f"  {name}: " + ", ".join(f"{g} {n}" for g, n in counts.items()))
    if "ignored_label_rows" in report:
        ignored = report["ignored_label_rows"]
        lines.append(f"  3차 실험 몫인 시드 {ignored['seed_from']} 이상 라벨 행 {ignored['count']}건은 읽지 않았습니다.")

    default = report["default_thresholds"]
    lines += ["", "[기본 임계값의 혼동 행렬] " + _thresholds(default["thresholds"])]
    lines += [_group_line(g, p) for g, p in default["groups"].items()]
    both = default["llm_vs_script"]
    lines.append(f"  llm 대 script: n={both['n']}, 정확도 {_pct(both['accuracy'])}, 균형 정확도 {_pct(both['balanced_accuracy'])}")

    cv = report["cross_validation"]
    title = "[맞춘 임계값의 층화 교차 검증] llm, script만 사용"
    if cv:
        title += f", {cv['folds']}겹, seed {cv['seed']}, 남겨 둔 겹의 예측 합산"
    lines += ["", title]
    lines += _score_lines(cv)
    if cv:
        lines.append("  겹별 정확도: " + ", ".join(_pct(a) for a in cv["fold_accuracy"]))
        distinct = Counter(_thresholds(t) for t in cv["fold_thresholds"])
        lines += [f"  겹에서 고른 임계값 ({n}겹): {t}" for t, n in distinct.items()]
        lines += [f"  오분류: {e['run_id']} 정답 {e['true']}, 예측 {e['predicted']}" for e in cv["errors"]]

    lopo = report["leave_one_program_out"]
    lines += ["", "[script 프로그램 하나씩 빼고 검증] 뺀 프로그램과 llm 실행 1/3을 검증에 쓰고 나머지로 임계값을 맞춤, 예측 합산"]
    if lopo is None:
        lines.append("  계산할 수 없습니다(llm 실행과 세 프로그램의 실행이 모두 필요합니다).")
    else:
        lines += _score_lines(lopo)
        for f in lopo["folds"]:
            lines.append(
                f"  {f['program']} 뺌: script {f['n_script_held_out']}건 재현율 {_pct(f['script_recall'])}, "
                f"llm {f['n_llm_held_out']}건, 임계값 {_thresholds(f['thresholds'])}"
            )
        lines += [f"  오분류: {e['run_id']} 정답 {e['true']}, 예측 {e['predicted']}" for e in lopo["errors"]]

    final = report["fitted_on_all"]
    lines += [
        "",
        f"[llm, script 전체({final['n_train']}건)에 맞춘 임계값을 사람 실행에 적용] 학습에 사람 실행은 없습니다.",
        "  " + _thresholds(final["thresholds"]),
        f"  학습 자료 안 정확도(참고): {_pct(final['in_sample']['accuracy'])}",
    ]
    lines += [_group_line(g, p) for g, p in final["human_predictions"].items()]
    for r in final["human_runs"]:
        feats = ", ".join(f"{k}={_num(v)}" for k, v in r["features"].items())
        lines.append(
            f"    {r['run_id']} ({r['group']}): 기본 {r['default_prediction']}, 맞춤 {r['fitted_prediction']} | {feats}"
        )

    lines += ["", "[다수 클래스 기준선] llm 대 script", _baseline_line(report["majority_baseline"])]

    lines += ["", "[클래스별 특징 중앙값] 값이 정의된 실행만 계산 (정의된 수/전체), -는 값 없음"]
    for name in FEATURES:
        cells = []
        for g, medians in report["feature_medians"].items():
            m = medians[name]
            share = f", 비율 {_pct(m['share'])}" if "share" in m else ""
            cells.append(f"{g} {_num(m['median'])} ({m['n_defined']}/{m['n']}{share})")
        lines.append(f"  {name}: " + " | ".join(cells))

    lines += ["", "[챌린지 신호]"]
    for g, c in report["challenge"].items():
        lines.append(
            f"  {g:<11} 실행 {c['runs']}건(C1 {c['runs_c1']}건): challenge_issued 받은 실행 {c['issued']}건 중 "
            f"이후 통과 {c['issued_then_passed']}건. 통과한 실행 {c['passed']}건(그중 issued 없이 통과 {c['passed_without_issued']}건)"
        )

    c1 = report["c1_only"]
    lines += ["", f"[조건 C1만의 llm 대 script] llm {c1['n_llm']}건, script {c1['n_script']}건", " 기본 임계값"]
    lines += _score_lines(c1["default_thresholds"])
    lines.append(" 맞춘 임계값의 교차 검증")
    lines += _score_lines(c1["cross_validation"])
    lines += [" 다수 클래스 기준선", _baseline_line(c1["majority_baseline"])]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(
        prog="python -m experiments.evaluate_classifier", description="Evaluate the session classifier."
    )
    parser.add_argument("--runs", type=Path, default=Path("runs"))
    parser.add_argument("--out", type=Path, default=Path("docs/classifier_eval.json"))
    args = parser.parse_args(argv)
    try:
        report = build_report(args.runs)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(summary_text(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
