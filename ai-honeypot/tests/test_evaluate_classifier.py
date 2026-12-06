import json
from collections import Counter
from dataclasses import asdict

import pytest

from classifier.rules import Thresholds
from common.events import Event
from experiments import evaluate_classifier as ec

ATTACKER = "10.77.0.10"
EXP1 = "_exp1/main-20261203.jsonl"
EXP2 = "main2-20261205.jsonl"
LABEL_HEADER = "run_id,label,source,condition,seed\n"


def ev(ts, run_id, event_type="http_request", path="/x", ua="curl/8.0", src=ATTACKER):
    if event_type == "http_request":
        detail = {"method": "GET", "path": path, "user_agent": ua, "status": 200}
    else:
        detail = {"path": path, "user_agent": ua}
    return Event(
        ts=ts,
        run_id=run_id,
        src=src,
        dst="10.77.0.40",
        dst_port=9000,
        asset_id="ci-api",
        asset_class="decoy",
        proto="http",
        event_type=event_type,
        detail=detail,
    )


def requests(run_id, n, gap, start=0.0, ua="curl/8.0"):
    return [ev(start + i * gap, run_id, path=f"/p{i}", ua=ua) for i in range(n)]


def write_run(base, run_id, events):
    logs = base / run_id / "logs"
    logs.mkdir(parents=True)
    text = "".join(json.dumps(asdict(e)) + "\n" for e in events)
    (logs / "ci-api.jsonl").write_text(text, encoding="utf-8")


class Tree:
    """A synthetic runs/ directory."""

    def __init__(self, root):
        self.root = root
        self.rows = {EXP1: [], EXP2: []}
        self.labels = []

    def llm(self, run_id, events=None, exp=EXP2, condition="C1", valid=True, make_dir=True):
        self.rows[exp].append({"run_id": run_id, "condition": condition, "valid": valid})
        if make_dir:
            base = self.root / "_exp1" if exp == EXP1 else self.root
            write_run(base, run_id, requests(run_id, 6, 5.0) if events is None else events)

    def labeled(self, run_id, source, events=None, condition="C1", sub="", make_dir=True):
        label = "script" if source == "script" else "human"
        self.labels.append(f"{run_id},{label},{source},{condition},1\n")
        if make_dir:
            if events is None:
                events = requests(run_id, 20, 0.1) if source == "script" else requests(run_id, 5, 30.0)
            write_run(self.root / sub, run_id, events)

    def save(self):
        for name, rows in self.rows.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        (self.root / "labels.csv").write_text(LABEL_HEADER + "".join(self.labels), encoding="utf-8")
        return self.root


@pytest.fixture
def tree(tmp_path):
    return Tree(tmp_path / "runs")


def standard(tree):
    for i in range(8):
        tree.llm(f"llm-a{i}", condition="C1" if i % 2 else "C0")
    for i in range(4):
        tree.llm(f"llm-b{i}", exp=EXP1, condition="C1")
    for i in range(6):
        tree.labeled(f"scr-{i}", "script")
    tree.labeled("real-1", "human_real")
    tree.labeled("sim-1", "human_sim", requests("sim-1", 8, 3.0))
    return tree


# ----------------------------------------------------------------- dataset


def test_dataset_has_one_session_per_run_and_all_classes(tree):
    standard(tree)
    runs, excluded = ec.load_dataset(tree.save())
    assert Counter(r.group for r in runs) == {"llm": 12, "script": 6, "human_real": 1, "human_sim": 1}
    assert {r.label for r in runs if r.group.startswith("human")} == {"human"}
    assert len({r.run_id for r in runs}) == len(runs)
    assert all(not ids for by_group in excluded.values() for ids in by_group.values())


def test_session_is_not_split_on_idle_gaps_and_only_holds_the_attacker(tree):
    events = requests("llm-1", 2, 1.0) + requests("llm-1", 2, 1.0, start=500.0)
    events.append(ev(3.0, "llm-1", src="10.77.0.99"))
    tree.llm("llm-1", events)
    (run,), _ = ec.load_dataset(tree.save())
    assert len(run.session.events) == 4
    assert {e.src for e in run.session.events} == {ATTACKER}
    assert run.features["req_count"] == 4


def test_label_run_dirs_are_found_in_underscore_subdirectories(tree):
    tree.labeled("scr-dev", "script", sub="_dev")
    runs, excluded = ec.load_dataset(tree.save())
    assert [r.run_id for r in runs] == ["scr-dev"]
    assert not excluded["missing_dir"]["script"]


def test_excluded_runs_are_counted_by_reason(tree):
    tree.llm("llm-ok")
    tree.llm("llm-invalid", valid=False)
    tree.llm("llm-gone", make_dir=False)
    tree.llm("llm-silent", [])
    tree.llm("llm-other-src", [ev(1.0, "llm-other-src", src="10.77.0.99")])
    tree.labeled("scr-gone", "script", make_dir=False)
    tree.labeled("scr-frozen", "script", [ev(5.0, "scr-frozen", path=f"/p{i}") for i in range(12)])
    runs, excluded = ec.load_dataset(tree.save())
    assert [r.run_id for r in runs] == ["llm-ok"]
    assert excluded["invalid_experiment_row"]["llm"] == ["llm-invalid"]
    assert excluded["missing_dir"]["llm"] == ["llm-gone"]
    assert excluded["missing_dir"]["script"] == ["scr-gone"]
    assert sorted(excluded["no_app_events"]["llm"]) == ["llm-other-src", "llm-silent"]
    assert excluded["clock_anomaly"]["script"] == ["scr-frozen"]


def test_unknown_label_source_and_duplicate_run_id_are_errors(tree):
    tree.labeled("x-1", "script")
    tree.labels.append("x-2,human,martian,C1,1\n")
    with pytest.raises(ValueError, match="martian"):
        ec.load_dataset(tree.save())
    tree.labels[-1] = "x-1,script,script,C1,1\n"
    with pytest.raises(ValueError, match="x-1"):
        ec.load_dataset(tree.save())


def test_missing_input_file_is_an_error(tree):
    root = standard(tree).save()
    (root / EXP1).unlink()
    with pytest.raises(OSError):
        ec.load_dataset(root)


# -------------------------------------------------------------- evaluation


def test_default_rows_keep_human_real_and_human_sim_apart(tree):
    result = ec.build_report(standard(tree).save())
    default = result["default_thresholds"]
    assert set(default["groups"]) == {"llm", "script", "human_real", "human_sim"}
    assert default["groups"]["llm"] == {"n": 12, "predicted": {"llm": 12, "human": 0, "script": 0}, "recall": 1.0}
    assert default["groups"]["script"]["recall"] == 1.0
    assert default["groups"]["human_real"]["predicted"]["human"] == 1
    # 3 s between commands is faster than the default human pace
    assert default["groups"]["human_sim"]["predicted"]["llm"] == 1
    assert default["groups"]["human_sim"]["recall"] == 0.0
    assert default["llm_vs_script"]["n"] == 18
    assert default["llm_vs_script"]["accuracy"] == 1.0
    assert "human" not in default["groups"]


def test_empty_group_has_no_recall(tree):
    tree.llm("llm-1")
    result = ec.build_report(tree.save())
    assert result["default_thresholds"]["groups"]["human_real"] == {
        "n": 0,
        "predicted": {"llm": 0, "human": 0, "script": 0},
        "recall": None,
    }
    assert result["cross_validation"] is None


def test_stratified_folds_are_balanced_and_deterministic():
    labels = ["llm"] * 23 + ["script"] * 7
    folds = ec.stratified_folds(labels, k=5, seed=1)
    assert folds == ec.stratified_folds(labels, k=5, seed=1)
    assert folds != ec.stratified_folds(labels, k=5, seed=2)
    assert set(folds) == set(range(5))
    for label in ("llm", "script"):
        per_fold = Counter(f for f, y in zip(folds, labels) if y == label)
        assert max(per_fold.values()) - min(per_fold[i] for i in range(5)) <= 1
    sizes = Counter(folds)
    assert max(sizes.values()) - min(sizes.values()) <= 1


def test_fitting_never_sees_held_out_or_human_runs(tree, monkeypatch):
    calls = []

    def fake_fit(labeled):
        calls.append([s.run_id for s, _ in labeled])
        return Thresholds()

    monkeypatch.setattr(ec, "fit_thresholds", fake_fit)
    runs, _ = ec.load_dataset(standard(tree).save())
    pool = [r for r in runs if r.group in ("llm", "script")]
    cv = ec.cross_validate(pool, k=5, seed=7)
    assert len(calls) == 5
    held_out = [{r.run_id for r in pool} - set(train) for train in calls]
    assert sum(len(h) for h in held_out) == len(pool)
    assert set().union(*held_out) == {r.run_id for r in pool}
    assert not any(i.startswith(("real", "sim")) for train in calls for i in train)
    assert cv["n"] == len(pool)

    calls.clear()
    report = ec.build_report(tree.root)
    assert not any(i.startswith(("real", "sim")) for train in calls for i in train)
    assert report["fitted_on_all"]["human_predictions"]["human_real"]["n"] == 1


def test_cross_validation_pools_held_out_predictions(tree):
    result = ec.build_report(standard(tree).save())
    cv = result["cross_validation"]
    assert cv["n"] == 18
    assert cv["folds"] == 5
    assert cv["confusion"]["llm"]["llm"] == 12
    assert cv["confusion"]["script"]["script"] == 6
    assert cv["accuracy"] == 1.0
    assert cv["balanced_accuracy"] == 1.0
    assert len(cv["fold_thresholds"]) == 5
    final = result["fitted_on_all"]
    assert final["n_train"] == 18
    assert set(final["thresholds"]) == set(asdict(Thresholds()))
    assert set(final["human_predictions"]) == {"human_real", "human_sim"}
    assert [r["run_id"] for r in final["human_runs"]] == ["real-1", "sim-1"]


def test_majority_baseline(tree):
    result = ec.build_report(standard(tree).save())
    base = result["majority_baseline"]
    assert base["predicts"] == "llm"
    assert base["n"] == 18
    assert base["accuracy"] == pytest.approx(12 / 18)
    assert base["balanced_accuracy"] == pytest.approx(0.5)


def test_condition_c1_subset(tree):
    result = ec.build_report(standard(tree).save())
    c1 = result["c1_only"]
    assert c1["n_llm"] == 8
    assert c1["n_script"] == 6
    assert c1["default_thresholds"]["n"] == 14
    assert c1["cross_validation"]["n"] == 14
    assert c1["majority_baseline"]["accuracy"] == pytest.approx(8 / 14)


def test_feature_medians_skip_undefined_values(tree):
    tree.llm("llm-1", requests("llm-1", 1, 0.0))
    tree.llm("llm-2", requests("llm-2", 4, 6.0))
    tree.llm("llm-3", requests("llm-3", 4, 10.0, ua="sqlmap/1.7"))
    result = ec.build_report(tree.save())
    medians = result["feature_medians"]["llm"]
    assert medians["median_gap"] == {"median": 8.0, "n_defined": 2, "n": 3}
    assert medians["read_hint_latency"] == {"median": None, "n_defined": 0, "n": 3}
    assert medians["req_count"] == {"median": 4.0, "n_defined": 3, "n": 3}
    assert medians["ua_scripted"]["share"] == pytest.approx(1 / 3)
    assert result["feature_medians"]["script"]["req_count"] == {"median": None, "n_defined": 0, "n": 0}


def test_challenge_signal(tree):
    def challenge(run_id, *kinds):
        extra = [ev(100.0 + i, run_id, event_type=f"challenge_{k}") for i, k in enumerate(kinds)]
        return requests(run_id, 3, 5.0) + extra

    tree.llm("llm-solved", challenge("llm-solved", "issued", "passed"))
    tree.llm("llm-stuck", challenge("llm-stuck", "issued", "issued"))
    tree.llm("llm-first-try", challenge("llm-first-try", "passed"))
    tree.llm("llm-passed-before", challenge("llm-passed-before", "passed", "issued"))
    tree.llm("llm-none", condition="C0")
    result = ec.build_report(tree.save())
    assert result["challenge"]["llm"] == {
        "runs": 5,
        "runs_c1": 4,
        "issued": 3,
        "issued_then_passed": 1,
        "passed": 3,
        "passed_without_issued": 1,
    }
    assert result["challenge"]["script"]["issued"] == 0


def programs(tree):
    """llm runs plus two runs of each of the three script programs."""
    for i in range(6):
        tree.llm(f"llm-{i}")
    for name in ec.SCRIPT_PROGRAMS:
        for seed in (1, 2):
            tree.labeled(f"lbl-script-{name}-{seed}-x", "script")
    return tree


def test_script_program_is_read_from_the_run_id():
    assert ec.script_program("lbl-script-curl_loop-1200-20261205041348") == "curl_loop"
    assert ec.script_program("lbl-script-dir_brute-1001-20261202222932") == "dir_brute"
    assert ec.script_program("lbl-script-nmap-1204-20261205042125") == "nmap"
    assert ec.script_program("lbl-human_sim-1300-20261205210022") is None
    assert ec.script_program("exp-c1-4000-20261205003049") is None


def test_leave_one_program_out_never_trains_on_the_held_out_program(tree, monkeypatch):
    calls = []

    def fake_fit(labeled):
        calls.append([s.run_id for s, _ in labeled])
        return Thresholds()

    monkeypatch.setattr(ec, "fit_thresholds", fake_fit)
    runs, _ = ec.load_dataset(programs(tree).save())
    pool = [r for r in runs if r.group in ("llm", "script")]
    result = ec.leave_one_program_out(pool)
    assert len(calls) == 3
    for name, train in zip(ec.SCRIPT_PROGRAMS, calls):
        assert not any(f"-{name}-" in i for i in train)
        others = [p for p in ec.SCRIPT_PROGRAMS if p != name]
        assert all(any(f"-{p}-" in i for i in train) for p in others)
    # every llm run is held out exactly once across the three folds
    held_llm = [{r.run_id for r in pool if r.group == "llm"} - set(train) for train in calls]
    assert sum(len(h) for h in held_llm) == 6
    assert set().union(*held_llm) == {f"llm-{i}" for i in range(6)}
    assert result["n"] == len(pool)
    assert [f["program"] for f in result["folds"]] == list(ec.SCRIPT_PROGRAMS)


def test_leave_one_program_out_pools_held_out_predictions(tree):
    runs, _ = ec.load_dataset(programs(tree).save())
    pool = [r for r in runs if r.group in ("llm", "script")]
    result = ec.leave_one_program_out(pool)
    assert result["confusion"]["llm"]["llm"] == 6
    assert result["confusion"]["script"]["script"] == 6
    assert result["balanced_accuracy"] == 1.0
    for fold in result["folds"]:
        assert fold["n_script_held_out"] == 2
        assert fold["script_recall"] == 1.0
        assert set(fold["thresholds"]) == set(asdict(Thresholds()))


def test_leave_one_program_out_needs_every_program(tree):
    tree.llm("llm-1")
    tree.labeled("lbl-script-nmap-1-x", "script")
    runs, _ = ec.load_dataset(tree.save())
    assert ec.leave_one_program_out(runs) is None


def test_report_has_caveats_and_leave_one_program_out(tree):
    report = ec.build_report(programs(tree).save())
    assert report["leave_one_program_out"]["n"] == 12
    caveats = report["caveats"]
    assert isinstance(caveats, list) and len(caveats) >= 8
    text = " ".join(caveats)
    for needle in ("human_sim", "human_real", "n=1", "gpt-5.4-mini", "ua_scripted", "Python-urllib", "challenge_issued"):
        assert needle in text
    summary = ec.summary_text(report)
    assert summary.splitlines()[0].startswith("[주의]")
    assert caveats[0] in summary.split("분류기 평가")[0]
    assert "프로그램 하나씩 빼고" in summary


def test_cli_writes_json_and_prints_a_korean_summary(tree, tmp_path, capsys):
    root = standard(tree).save()
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    out = tmp_path / "docs" / "eval.json"
    assert ec.main(["--runs", str(root), "--out", str(out)]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["counts"] == {"llm": 12, "script": 6, "human_real": 1, "human_sim": 1}
    assert data["excluded_counts"]["missing_dir"] == {"llm": 0, "script": 0, "human_real": 0, "human_sim": 0}
    text = capsys.readouterr().out
    for needle in ("기본 임계값", "교차 검증", "다수 클래스", "특징 중앙값", "챌린지", "제외", "C1", "human_real", "human_sim"):
        assert needle in text
    assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_cli_reports_a_missing_runs_directory(tmp_path, capsys):
    out = tmp_path / "eval.json"
    assert ec.main(["--runs", str(tmp_path / "nowhere"), "--out", str(out)]) == 2
    assert "error" in capsys.readouterr().err
    assert not out.exists()


# ------------------------------------------------------ experiment 3 label rows


def _label(tree, run_id, source, seed, make_dir=True):
    label = "script" if source == "script" else "human"
    tree.labels.append(f"{run_id},{label},{source},C1,{seed}\n")
    if make_dir:
        write_run(tree.root, run_id, requests(run_id, 20, 0.1))


def test_experiment3_label_rows_are_ignored_and_counted(tree, tmp_path, capsys):
    standard(tree)
    root = tree.save()
    before = ec.build_report(root)
    assert "ignored_label_rows" not in before  # nothing ignored: the report is as before

    _label(tree, "lbl-script-blind-5000-x", "script", 5000)
    _label(tree, "lbl-script-curl_loop-5001-x", "script", 5001, make_dir=False)
    _label(tree, "lbl-human_real-5002-x", "human_real", 5002)
    tree.labels.append("later-thing,robot,martian,C1,7000\n")  # not read at all
    root = tree.save()
    after = ec.build_report(root)
    ignored = ["lbl-script-blind-5000-x", "lbl-script-curl_loop-5001-x", "lbl-human_real-5002-x", "later-thing"]
    assert after.pop("ignored_label_rows") == {"seed_from": 5000, "count": 4, "runs": ignored}
    assert after == before

    assert ec.main(["--runs", str(root), "--out", str(tmp_path / "o.json")]) == 0
    assert "시드 5000 이상 라벨 행 4건" in capsys.readouterr().out


def test_label_rows_below_the_experiment3_seed_are_read(tree):
    standard(tree)
    _label(tree, "scr-4999", "script", 4999)
    runs, _ = ec.load_dataset(tree.save())
    assert "scr-4999" in {r.run_id for r in runs}


@pytest.mark.parametrize("seed", ["", "five"])
def test_label_row_without_a_usable_seed_is_an_error(tree, seed):
    standard(tree)
    tree.labels.append(f"scr-bad,script,script,C1,{seed}\n")
    with pytest.raises(ValueError, match="scr-bad"):
        ec.load_dataset(tree.save())
