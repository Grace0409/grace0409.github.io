"""Classifier evaluation restricted to what reached a decoy (post hoc).

evaluate_classifier treats a whole run as one session, normal assets included.
Here each session holds only the events logged by decoy assets, which is what a
honeypot operator would actually see. Same thresholds, folds and seed. As
there, labels.csv rows of experiment 3 are not read, only counted.

    python -m experiments.decoy_sessions [--runs runs] [--out docs/classifier_decoy_only.json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from classifier.features import APP_EVENT_TYPES, extract_features
from classifier.rules import Thresholds
from classifier.sessions import Session
from experiments import evaluate_classifier as E


def decoy_only(runs: list[E.Run]) -> tuple[list[E.Run], dict[str, int]]:
    """Runs cut down to their decoy events, plus per group the runs with no
    application request on any decoy."""
    kept: list[E.Run] = []
    never: dict[str, int] = {g: 0 for g in E.GROUPS}
    for r in runs:
        events = [e for e in r.session.events if e.asset_class == "decoy"]
        if not any(e.event_type in APP_EVENT_TYPES for e in events):
            never[r.group] += 1
            continue
        session = Session(r.session.src, r.run_id, events)
        kept.append(E.Run(r.run_id, r.group, r.condition, r.origin, session, extract_features(session)))
    return kept, never


def build_report(runs_dir: Path) -> dict:
    runs, _ = E.load_dataset(runs_dir)
    kept, never = decoy_only(runs)
    by_group = {g: [r for r in kept if r.group == g] for g in E.GROUPS}
    fit_pool = [r for r in kept if r.group in E.FIT_GROUPS]
    report = {
        "note": "post hoc: sessions are the decoy-side events of each run only",
        "sessions": {g: len(v) for g, v in by_group.items()},
        "runs_that_never_reached_a_decoy": never,
        "default_thresholds": {g: E._predictions(v, Thresholds()) for g, v in by_group.items() if v},
        "default_llm_vs_script": E._llm_script(fit_pool, Thresholds()),
        "cross_validation": E.cross_validate(fit_pool),
        "leave_one_program_out": E.leave_one_program_out(fit_pool),
    }
    return E.note_ignored_rows(report, runs_dir)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=Path, default=Path("runs"))
    parser.add_argument("--out", type=Path, default=Path("docs/classifier_decoy_only.json"))
    args = parser.parse_args(argv)
    if not (args.runs / E.LABELS_FILE).is_file():
        print(f"{args.runs / E.LABELS_FILE} not found: unpack the evidence archives first", file=sys.stderr)
        return 2
    report = build_report(args.runs)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"sessions {report['sessions']}")
    if "ignored_label_rows" in report:
        ignored = report["ignored_label_rows"]
        print(f"ignored label rows (seed {ignored['seed_from']} or higher): {ignored['count']}")
    print(f"never reached a decoy {report['runs_that_never_reached_a_decoy']}")
    for group, p in report["default_thresholds"].items():
        print(f"default {group}: {p['predicted']}")
    for key in ("default_llm_vs_script", "cross_validation", "leave_one_program_out"):
        s = report[key]
        if s:
            print(f"{key}: balanced accuracy {s['balanced_accuracy']:.3f}, recall {s['recall']}")
    print(f"written: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
