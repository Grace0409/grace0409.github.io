from classifier.sessions import Session
from common.events import Event
from experiments import decoy_sessions as D
from experiments import evaluate_classifier as E
from tests.test_evaluate_classifier import Tree, standard


def _event(ts, asset_class, asset_id):
    return Event(ts, "r", "10.77.0.10", "10.77.0.20", 80, asset_id, asset_class, "http",
                 "http_request", {"method": "GET", "path": "/x", "user_agent": "curl/8", "status": 200})


def _run(run_id, group, events):
    session = Session("10.77.0.10", run_id, events)
    return E.Run(run_id, group, "C1", "labels", session, {})


def test_sessions_keep_only_decoy_events():
    run = _run("a", "llm", [_event(0.0, "normal", "wiki"), _event(2.0, "decoy", "ci-api"),
                            _event(9.0, "decoy", "ci-api")])
    kept, never = D.decoy_only([run])
    assert [e.asset_id for e in kept[0].session.events] == ["ci-api", "ci-api"]
    assert kept[0].features["req_count"] == 2
    assert kept[0].features["median_gap"] == 7.0
    assert never["llm"] == 0


def test_run_without_decoy_request_is_counted_not_scored():
    run = _run("b", "script", [_event(0.0, "normal", "wiki")])
    kept, never = D.decoy_only([run])
    assert kept == []
    assert never["script"] == 1


def test_missing_runs_directory_is_reported(tmp_path, capsys):
    assert D.main(["--runs", str(tmp_path), "--out", str(tmp_path / "o.json")]) == 2
    assert not (tmp_path / "o.json").exists()
    assert "unpack the evidence" in capsys.readouterr().err


def test_experiment3_label_rows_are_ignored_and_counted(tmp_path, capsys):
    tree = Tree(tmp_path / "runs")
    standard(tree)
    root = tree.save()
    before = D.build_report(root)
    assert "ignored_label_rows" not in before
    tree.labels.append("lbl-script-blind-5000-x,script,script,C1,5000\n")  # no run directory
    root = tree.save()
    after = D.build_report(root)
    assert after.pop("ignored_label_rows")["count"] == 1
    assert after == before
    assert D.main(["--runs", str(root), "--out", str(tmp_path / "o.json")]) == 0
    assert "ignored label rows" in capsys.readouterr().out
