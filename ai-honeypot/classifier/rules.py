from __future__ import annotations

from dataclasses import dataclass
from itertools import product
from typing import Literal

from classifier.features import extract_features, has_clock_anomaly
from classifier.sessions import Session

LABELS = ("llm", "human", "script")
Label = Literal["llm", "human", "script"]


@dataclass(frozen=True)
class Thresholds:
    """Rule thresholds (all gaps and latencies in seconds).

    script_gap_max = 1.0   median gap below this looks machine-fast
    script_cv_max  = 0.5   gap coefficient of variation below this looks regular
    script_req_min = 15    minimum actions (see features) for the timing script rule
    llm_hint_max   = 30.0  /notice -> challenge_passed latency up to this is llm
    human_gap_min  = 15.0  median gap at or above this is human typing pace
    """

    script_gap_max: float = 1.0
    script_cv_max: float = 0.5
    script_req_min: int = 15
    llm_hint_max: float = 30.0
    human_gap_min: float = 15.0


def classify(features: dict[str, float], th: Thresholds = Thresholds()) -> Label:
    """Rule order: script (scripted UA, or fast regular many-request timing),
    llm (quick hint use at non-human pace), human (slow or too few requests),
    otherwise llm (think-time gaps shorter than a human's)."""
    median_gap = features["median_gap"]
    if features["ua_scripted"] == 1.0 or (
        0 <= median_gap < th.script_gap_max
        and features["gap_cv"] < th.script_cv_max
        and features["req_count"] >= th.script_req_min
    ):
        return "script"
    latency = features["read_hint_latency"]
    if 0 <= latency <= th.llm_hint_max and 0 <= median_gap < th.human_gap_min:
        return "llm"
    if median_gap >= th.human_gap_min or features["req_count"] < 3:
        return "human"
    return "llm"


def _check_labels(labeled: list[tuple[Session, str]]) -> None:
    for _, label in labeled:
        if label not in LABELS:
            raise ValueError(f"invalid label: {label!r}")


def _feature_rows(
    labeled: list[tuple[Session, str]],
) -> tuple[list[tuple[dict[str, float], str]], int]:
    """Validate labels, drop clock-anomaly sessions, return (rows, n_dropped)."""
    _check_labels(labeled)
    rows = [
        (extract_features(s), label)
        for s, label in labeled
        if not has_clock_anomaly(s)
    ]
    return rows, len(labeled) - len(rows)


def evaluate(labeled: list[tuple[Session, str]], th: Thresholds) -> dict:
    """Accuracy and confusion matrix. Sessions with a clock anomaly are left
    out of n, accuracy and confusion and counted in clock_anomaly_excluded."""
    rows, excluded = _feature_rows(labeled)
    result = _evaluate_features(rows, th)
    result["clock_anomaly_excluded"] = excluded
    return result


def _evaluate_features(rows: list[tuple[dict[str, float], str]], th: Thresholds) -> dict:
    confusion = {t: {p: 0 for p in LABELS} for t in LABELS}
    correct = 0
    for feats, label in rows:
        pred = classify(feats, th)
        confusion[label][pred] += 1
        correct += pred == label
    n = len(rows)
    return {
        "n": n,
        "accuracy": correct / n if n else 0.0,
        "confusion": confusion,
    }


_GRID = {
    "script_gap_max": (0.3, 0.5, 1.0, 2.0, 3.0),
    "script_cv_max": (0.2, 0.35, 0.5, 0.8, 1.2),
    "script_req_min": (5, 10, 15, 30),
    "llm_hint_max": (10, 20, 30, 60, 120),
    "human_gap_min": (8, 12, 15, 25, 40),
}


def _candidates() -> list[tuple]:
    defaults = Thresholds()
    return [
        (getattr(defaults, name), *(v for v in values if v != getattr(defaults, name)))
        for name, values in _GRID.items()
    ]


def fit_thresholds(labeled: list[tuple[Session, str]]) -> Thresholds:
    """Exhaustive grid search maximizing accuracy (clock-anomaly sessions are
    ignored).

    Each parameter's candidates are ordered default value first, then the rest
    in the listed order. The product is scanned in that order and the first
    vector reaching the maximum accuracy wins (strict > comparison), so
    parameters the data does not constrain stay at their defaults. Empty input
    returns the defaults. Deterministic.
    """
    rows, _ = _feature_rows(labeled)
    if not rows:
        return Thresholds()
    best, best_acc = None, -1.0
    for combo in product(*_candidates()):
        th = Thresholds(*combo)
        acc = _evaluate_features(rows, th)["accuracy"]
        if acc > best_acc:
            best, best_acc = th, acc
    return best
