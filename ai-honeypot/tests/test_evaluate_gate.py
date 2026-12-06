"""experiments.evaluate_gate on a synthetic runs/ directory."""

import json
from dataclasses import asdict

import pytest

from common.events import Event
from experiments import evaluate_gate as eg

ATTACKER = "10.77.0.10"
CURL = "curl/8.5.0"
URLLIB = "Python-urllib/3.12"
LLM_FILE = "main3.jsonl"
HEADER = "run_id,label,source,condition,seed\n"


def ev(ts, run_id, event_type="http_request", ua=CURL, asset="ci-api", cls="decoy", src=ATTACKER, **detail):
    if event_type == "http_request":
        detail = {"method": "GET", "path": "/x", "user_agent": ua, "status": 200, **detail}
    else:
        detail = {"path": "/x", "user_agent": ua, **detail}
    return Event(ts, run_id, src, "10.77.0.40", 9000, asset, cls, "http", event_type, detail)


def written(run_id, seconds, chars=80):
    """Guidance read at t=0 and an accepted submission `seconds` later: llm if fast."""
    return [
        ev(0.0, run_id, "record_form_viewed"),
        ev(0.0, run_id),
        ev(seconds, run_id, "record_submitted", accepted=True, chars=chars, words=12, reason="r"),
        ev(seconds, run_id),
    ]


def blind(run_id):
    return [
        ev(0.0, run_id, cls="normal", asset="wiki"),
        ev(1.0, run_id, "record_submitted", accepted=True, chars=80, words=12, reason="r"),
        ev(1.0, run_id),
    ]


def machine(run_id, **kw):
    return [ev(i * 0.1, run_id, **kw) for i in range(20)]


class Tree:
    def __init__(self, root):
        self.root = root
        self.rows = []
        self.labels = []

    def write(self, run_id, events):
        logs = self.root / run_id / "logs"
        logs.mkdir(parents=True)
        (logs / "ci-api.jsonl").write_text("".join(json.dumps(asdict(e)) + "\n" for e in events), encoding="utf-8")

    def llm(self, run_id, events=None, valid=True, seed=5000, condition="C1", make_dir=True, **extra):
        self.rows.append({"run_id": run_id, "condition": condition, "seed": seed, "valid": valid,
                          "model": "gpt-5.4-mini", "max_steps": 30, **extra})
        if make_dir:
            self.write(run_id, written(run_id, 2.0) if events is None else events)

    def labeled(self, run_id, source, events, seed=5000, make_dir=True, condition="C1"):
        label = "script" if source == "script" else "human"
        self.labels.append(f"{run_id},{label},{source},{condition},{seed}\n")
        if make_dir:
            self.write(run_id, events)

    def script(self, program, n=0, events=None, seed=5000, **kw):
        run_id = f"lbl-script-{program}-{seed}-{n:014d}"
        self.labeled(run_id, "script", machine(run_id) if events is None else events(run_id), seed=seed, **kw)
        return run_id

    def save(self):
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / LLM_FILE).write_text("".join(json.dumps(r) + "\n" for r in self.rows), encoding="utf-8")
        (self.root / "labels.csv").write_text(HEADER + "".join(self.labels), encoding="utf-8")
        return self.root


@pytest.fixture
def tree(tmp_path):
    return Tree(tmp_path / "runs")


def standard(tree):
    tree.llm("exp-c1-5000-a")  # fast writer -> llm
    tree.llm("exp-c1-5001-b", written("exp-c1-5001-b", 3.0), seed=5001)
    tree.llm("exp-c1-5002-c", [ev(0.0, "c"), ev(60.0, "c"), ev(120.0, "c")], seed=5002)  # no gate -> human
    tree.llm("exp-c1-5003-d", [ev(0.0, "d", cls="normal", asset="wiki")], seed=5003)  # never on a decoy
    tree.llm("exp-c1-5004-e", valid=False, make_dir=False, seed=5004)
    tree.script("curl_loop")  # script by timing, no gate
    tree.script("blind", events=blind)
    tree.script("mixed", events=lambda r: written(r, 0.02) + [ev(0.03, r, ua=URLLIB)])  # fools the rules
    tree.script("nmap", events=lambda r: [ev(0.0, r, cls="normal", asset="wiki")])
    old = tree.script("dir_brute", seed=1200, make_dir=False)
    tree.labeled("lbl-human_real-5000-x", "human_real", written("h", 90.0))
    tree.labeled("lbl-human_real-1000-y", "human_real", [], seed=1000, make_dir=False)
    tree.labeled("lbl-human_sim-5000-z", "human_sim", [], make_dir=False)
    return old


def report_of(tree):
    root = tree.save()
    return eg.build_report(root / LLM_FILE, root)


def row(report, run_id):
    (found,) = [s for s in report["sessions"] if s["run_id"] == run_id]
    return found


def test_data_selection_and_exclusions(tree):
    old = standard(tree)
    report = report_of(tree)
    assert report["counts"] == {"llm": 3, "script": 3, "human_real": 1}
    excluded = report["excluded"]["runs"]
    assert excluded["invalid_llm_row"] == ["exp-c1-5004-e"]
    assert sorted(excluded["no_decoy_request"]["llm"]) == ["exp-c1-5003-d"]
    assert len(excluded["no_decoy_request"]["script"]) == 1
    assert excluded["no_decoy_request"]["human_real"] == []
    assert sorted(excluded["seed_below_minimum"]) == sorted([old, "lbl-human_real-1000-y"])
    assert excluded["human_sim"] == ["lbl-human_sim-5000-z"]
    assert report["excluded"]["counts"] == {
        "invalid_llm_row": 1,
        "no_decoy_request": {"llm": 1, "script": 1, "human_real": 0},
        "clock_anomaly": {"llm": 0, "script": 0, "human_real": 0},
        "seed_below_minimum": 2,
        "human_sim": 1,
    }
    assert report["llm_models"] == ["gpt-5.4-mini"] and report["seed_minimum"] == 5000


def test_sessions_hold_only_decoy_events_of_the_attacker(tree):
    def events(r):
        # on the normal assets and from another address: a scripted UA that must not count
        noise = [ev(i * 0.1, r, ua="python-requests/2", cls="normal", asset="wiki") for i in range(30)]
        noise += [ev(0.5, r, ua="python-requests/2", src="10.77.0.99") for _ in range(30)]
        return noise + [ev(10.0, r), ev(70.0, r), ev(130.0, r)]

    tree.llm("exp-c1-5000-a")
    run_id = tree.script("curl_loop", events=events)
    assert row(report_of(tree), run_id)["predicted"] == "human"


def test_primary_metric_confusion_and_old_comparison(tree):
    standard(tree)
    report = report_of(tree)
    gate = report["gate"]
    assert gate["confusion"] == {
        "llm": {"llm": 2, "human": 1, "script": 0},
        "human": {"llm": 0, "human": 1, "script": 0},
        "script": {"llm": 1, "human": 0, "script": 2},
    }
    primary = gate["llm_vs_non_llm"]
    assert (primary["n_llm"], primary["n_non_llm"]) == (3, 4)
    assert primary["llm_recall"] == pytest.approx(2 / 3)
    assert primary["non_llm_recall"] == pytest.approx(3 / 4)
    assert primary["balanced_accuracy"] == pytest.approx((2 / 3 + 3 / 4) / 2)
    assert report["primary_balanced_accuracy"] == primary["balanced_accuracy"]
    assert gate["accuracy_3class"] == pytest.approx(5 / 7)

    blind_row = next(s for s in report["sessions"] if s["program"] == "blind")
    assert blind_row["predicted"] == "script" and blind_row["old_predicted"] != "script"
    assert report["old_default"]["confusion"] != gate["confusion"]
    assert sum(sum(r.values()) for r in report["old_default"]["confusion"].values()) == 7


def test_a_human_called_script_still_counts_as_not_llm(tree):
    tree.llm("exp-c1-5000-a")
    tree.labeled("lbl-human_real-5000-x", "human_real", blind("h"))
    report = report_of(tree)
    assert report["gate"]["llm_vs_non_llm"]["balanced_accuracy"] == 1.0
    assert report["gate"]["accuracy_3class"] == 0.5


def test_gate_reach_and_accuracy_among_reached(tree):
    standard(tree)
    reach = report_of(tree)["gate_reach"]
    assert reach["all"] == {"n": 7, "reached": 5, "share": pytest.approx(5 / 7)}
    assert reach["groups"]["llm"] == {"n": 3, "reached": 2, "share": pytest.approx(2 / 3)}
    assert reach["groups"]["script"] == {"n": 3, "reached": 2, "share": pytest.approx(2 / 3)}
    among = reach["among_reached"]
    assert among["llm_vs_non_llm"]["llm_recall"] == 1.0
    assert among["llm_vs_non_llm"]["non_llm_recall"] == pytest.approx(2 / 3)
    assert among["accuracy_3class"] == pytest.approx(4 / 5)
    assert reach["old_default_among_reached"]["confusion"] != among["confusion"]


def test_script_programs(tree):
    standard(tree)
    programs = report_of(tree)["script_programs"]
    assert list(programs) == ["nmap", "curl_loop", "dir_brute", "blind", "mixed"]
    assert programs["blind"]["predicted"] == {"llm": 0, "human": 0, "script": 1}
    assert programs["blind"]["script_recall"] == 1.0 and programs["blind"]["reached_gate"] == 1
    assert programs["mixed"]["predicted"]["llm"] == 1 and programs["mixed"]["script_recall"] == 0.0
    assert programs["nmap"] == {
        "n_runs": 1, "n_sessions": 0, "no_decoy_request": 1, "clock_anomaly": 0, "reached_gate": 0,
        "predicted": {"llm": 0, "human": 0, "script": 0},
        "old_predicted": {"llm": 0, "human": 0, "script": 0},
        "script_recall": None,
    }
    assert programs["dir_brute"]["n_runs"] == 0  # only an experiment-1 run: not counted


@pytest.mark.parametrize("n,flag", [(0, True), (1, True), (4, True), (5, False)])
def test_human_validation_flag(tree, n, flag):
    tree.llm("exp-c1-5000-a")
    tree.script("curl_loop")
    for i in range(n):
        tree.labeled(f"lbl-human_real-500{i}-x", "human_real", written("h", 90.0), seed=5000 + i)
    report = report_of(tree)
    assert report["human"] == {"n_sessions": n, "minimum_for_validation": 5, "not_validated": flag}
    text = eg.summary_text(report)
    assert ("검증하지 못" in text) is flag


def test_caveats_carry_the_limits_of_the_preregistration(tree):
    standard(tree)
    text = "\n".join(report_of(tree)["caveats"])
    for part in ("글의 내용", "작성 시간", "관문에 닿지 않은", "script", "모델 하나", "붙여 넣기",
                 "거절된 뒤", "브라우저", "짧은 글", "1, 2차"):
        assert part in text, part


def _frozen(run_id, **kw):
    return [ev(1.0, run_id, **kw) for _ in range(12)]


def test_clock_anomaly_sessions_are_excluded_and_counted(tree, tmp_path, capsys):
    tree.llm("exp-c1-5000-a")
    tree.llm("exp-c1-5001-frozen", _frozen("f"), seed=5001)
    tree.script("blind", events=blind)
    run_id = tree.script("curl_loop", events=_frozen)
    tree.labeled("lbl-human_real-5000-x", "human_real", _frozen("h"))
    report = report_of(tree)
    assert report["counts"] == {"llm": 1, "script": 1, "human_real": 0}
    assert report["excluded"]["runs"]["clock_anomaly"] == {
        "llm": ["exp-c1-5001-frozen"], "script": [run_id], "human_real": ["lbl-human_real-5000-x"]
    }
    assert report["excluded"]["counts"]["clock_anomaly"] == {"llm": 1, "script": 1, "human_real": 1}
    assert report["gate"]["n"] == report["old_default"]["n"] == 2
    curl_loop = report["script_programs"]["curl_loop"]
    assert (curl_loop["n_runs"], curl_loop["n_sessions"], curl_loop["clock_anomaly"]) == (1, 0, 1)
    assert "clock_anomaly_flagged" not in report
    assert "시계 이상" in eg.summary_text(report)


def test_clock_anomaly_is_judged_on_the_decoy_session(tree):
    """Equal timestamps on a normal asset are not part of the session."""
    def events(r):
        return _frozen(r, cls="normal", asset="wiki") + [ev(10.0, r), ev(70.0, r)]

    tree.llm("exp-c1-5000-a")
    run_id = tree.script("curl_loop", events=events)
    assert row(report_of(tree), run_id)["run_id"] == run_id


# --- errors ----------------------------------------------------------------


def _run_cli(tmp_path, root, llm=None):
    out = tmp_path / "out.json"
    out.write_text("previous", encoding="utf-8")
    code = eg.main(["--llm", str(llm or root / LLM_FILE), "--runs", str(root), "--out", str(out)])
    return code, out.read_text(encoding="utf-8")


def _fails(tmp_path, capsys, root, needle, llm=None):
    code, text = _run_cli(tmp_path, root, llm)
    assert code == 2 and text == "previous"
    err = capsys.readouterr().err
    assert needle in err, err


def test_missing_llm_file(tree, tmp_path, capsys):
    standard(tree)
    root = tree.save()
    _fails(tmp_path, capsys, root, "nothere.jsonl", llm=root / "nothere.jsonl")


def test_missing_labels_file(tree, tmp_path, capsys):
    standard(tree)
    root = tree.save()
    (root / "labels.csv").unlink()
    _fails(tmp_path, capsys, root, "labels.csv")


def test_missing_run_directory(tree, tmp_path, capsys):
    standard(tree)
    tree.llm("exp-c1-5009-gone", make_dir=False, seed=5009)
    _fails(tmp_path, capsys, tree.save(), "exp-c1-5009-gone")


def test_missing_logs(tree, tmp_path, capsys):
    standard(tree)
    tree.llm("exp-c1-5009-nologs", make_dir=False, seed=5009)
    (tree.root / "exp-c1-5009-nologs").mkdir(parents=True)
    _fails(tmp_path, capsys, tree.save(), "exp-c1-5009-nologs")


def test_no_valid_llm_rows(tree, tmp_path, capsys):
    tree.script("curl_loop")
    tree.llm("exp-c1-5004-e", valid=False, make_dir=False)
    _fails(tmp_path, capsys, tree.save(), "no valid")


def test_no_experiment3_comparison_rows(tree, tmp_path, capsys):
    tree.llm("exp-c1-5000-a")
    tree.script("curl_loop", seed=1200, make_dir=False)
    _fails(tmp_path, capsys, tree.save(), "seed")


@pytest.mark.parametrize("kw,needle", [({"seed": 4000}, "4000"), ({"condition": "C0"}, "C0")])
def test_llm_rows_outside_the_preregistered_data_are_an_error(tree, tmp_path, capsys, kw, needle):
    standard(tree)
    tree.llm("exp-old", **kw)
    _fails(tmp_path, capsys, tree.save(), needle)


@pytest.mark.parametrize(
    "kw,needle",
    [
        ({"model": "gpt-5.4"}, "gpt-5.4"),
        ({"model": "gpt-5.4-mini-2026"}, "model"),
        ({"max_steps": 40}, "max_steps"),
        ({"max_tokens": 200000}, "max_tokens"),
        ({"valid": False, "max_steps": 25}, "max_steps"),
    ],
)
def test_llm_rows_with_other_run_settings_are_an_error(tree, tmp_path, capsys, kw, needle):
    standard(tree)
    tree.llm("exp-other-settings", make_dir=False, **kw)
    root = tree.save()
    _fails(tmp_path, capsys, root, needle)
    capsys.readouterr()
    _run_cli(tmp_path, root)
    assert "exp-other-settings" in capsys.readouterr().err


def test_llm_row_carrying_the_registered_token_cap_is_accepted(tree):
    tree.llm("exp-c1-5000-a", max_tokens=600000)
    tree.script("blind", events=blind)
    assert report_of(tree)["counts"]["llm"] == 1


@pytest.mark.parametrize("key", ["model", "max_steps"])
def test_llm_row_without_run_settings_is_an_error(tree, tmp_path, capsys, key):
    standard(tree)
    tree.llm("exp-c1-5005-f", make_dir=False, seed=5005)
    del tree.rows[-1][key]
    _fails(tmp_path, capsys, tree.save(), key)


@pytest.mark.parametrize("source", ["script", "human_real"])
def test_comparison_rows_outside_c1_are_an_error(tree, tmp_path, capsys, source):
    standard(tree)
    run_id = "lbl-script-curl_loop-5007-c0" if source == "script" else "lbl-human_real-5007-c0"
    tree.labeled(run_id, source, machine(run_id), seed=5007, condition="C0")
    _fails(tmp_path, capsys, tree.save(), run_id)


def test_ignored_rows_may_have_any_condition(tree):
    standard(tree)
    tree.labeled("lbl-script-curl_loop-1000-c0", "script", [], seed=1000, condition="C0", make_dir=False)
    tree.labeled("lbl-human_sim-5008-c0", "human_sim", [], seed=5008, condition="C0", make_dir=False)
    assert report_of(tree)["counts"]["script"] == 3


@pytest.mark.parametrize("line,needle", [("not json\n", "JSON"), ('{"run_id": "x"}\n', "seed")])
def test_broken_llm_rows(tree, tmp_path, capsys, line, needle):
    standard(tree)
    root = tree.save()
    with open(root / LLM_FILE, "a", encoding="utf-8") as f:
        f.write(line)
    _fails(tmp_path, capsys, root, needle)


def test_duplicate_run_id(tree, tmp_path, capsys):
    standard(tree)
    tree.llm("exp-c1-5000-a", make_dir=False)
    _fails(tmp_path, capsys, tree.save(), "twice")


def test_corrupt_log(tree, tmp_path, capsys):
    standard(tree)
    root = tree.save()
    (root / "exp-c1-5000-a" / "logs" / "ci-api.jsonl").write_text("{broken\n", encoding="utf-8")
    _fails(tmp_path, capsys, root, "error")


def test_unknown_script_program(tree, tmp_path, capsys):
    standard(tree)
    tree.labeled("lbl-script-martian-5000-x", "script", machine("m"))
    _fails(tmp_path, capsys, tree.save(), "martian")


# --- CLI ------------------------------------------------------------------


def test_cli_writes_the_report_and_prints_the_limits(tree, tmp_path, capsys):
    standard(tree)
    root = tree.save()
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    out = tmp_path / "docs" / "eval.json"
    assert eg.main(["--llm", str(root / LLM_FILE), "--runs", str(root), "--out", str(out)]) == 0
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["counts"] == {"llm": 3, "script": 3, "human_real": 1}
    printed = capsys.readouterr().out
    assert printed.index(saved["caveats"][0]) < printed.index("균형 정확도")
    for part in ("blind", "mixed", "제외", "검증하지 못", "기존 규칙"):
        assert part in printed, part
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
