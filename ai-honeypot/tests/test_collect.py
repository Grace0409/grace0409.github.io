"""Label collector without Docker: LabRun and the drivers are replaced by fakes."""

import csv
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents import collect
from agents.collect import LABEL_FOR_SOURCE, append_label, main, make_run_id
from tools.lab_run import LabError

COLUMNS = ["run_id", "label", "source", "condition", "seed"]


def _rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# --- append_label --------------------------------------------------------------
def test_label_mapping():
    assert LABEL_FOR_SOURCE["script"] == "script"
    assert LABEL_FOR_SOURCE["human_sim"] == "human"
    assert LABEL_FOR_SOURCE["human_real"] == "human"
    assert LABEL_FOR_SOURCE["llm"] == "llm"


def test_append_label_header_once_and_roundtrip(tmp_path):
    p = tmp_path / "runs" / "labels.csv"
    append_label(p, "lbl-script-nmap-1000-20261202000000", "script", "script", "C1", 1000)
    append_label(p, "lbl-human_sim-1001-20261202000100", "human", "human_sim", "C0", 1001)
    text = p.read_text(encoding="utf-8")
    assert text.count("run_id,label,source,condition,seed") == 1
    assert text.splitlines()[0] == ",".join(COLUMNS)
    rows = _rows(p)
    assert rows == [
        {"run_id": "lbl-script-nmap-1000-20261202000000", "label": "script", "source": "script",
         "condition": "C1", "seed": "1000"},
        {"run_id": "lbl-human_sim-1001-20261202000100", "label": "human", "source": "human_sim",
         "condition": "C0", "seed": "1001"},
    ]


def test_append_label_does_not_rewrite_header_for_existing_file(tmp_path):
    p = tmp_path / "labels.csv"
    p.write_text(",".join(COLUMNS) + "\n", encoding="utf-8")
    append_label(p, "r1", "human", "human_real", "C1", 5)
    assert p.read_text(encoding="utf-8").count("run_id,") == 1


@pytest.mark.parametrize(
    "run_id,label,source,condition,seed",
    [
        ("r1", "human", "script", "C1", 1),  # wrong pair
        ("r1", "script", "human_sim", "C1", 1),
        ("r1", "script", "nonsense", "C1", 1),  # unknown source
        ("r1", "robot", "script", "C1", 1),  # unknown label
        ("r1", "script", "script", "C2", 1),  # unknown condition
        ("r1", "script", "script", "C1", "1000"),  # seed not int
        ("r1", "script", "script", "C1", True),
        ("bad id,x", "script", "script", "C1", 1),
        ("", "script", "script", "C1", 1),
    ],
)
def test_append_label_validates_and_writes_nothing(tmp_path, run_id, label, source, condition, seed):
    p = tmp_path / "labels.csv"
    with pytest.raises(ValueError):
        append_label(p, run_id, label, source, condition, seed)
    assert not p.exists()


def test_make_run_id_format_and_valid():
    from datetime import datetime

    now = datetime(2026, 12, 2, 13, 4, 5)
    assert make_run_id("script", "curl_loop", 1000, now) == "lbl-script-curl_loop-1000-20261202130405"
    assert make_run_id("human_sim", None, 1003, now) == "lbl-human_sim-1003-20261202130405"
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,40}", make_run_id("script", "dir_brute", 1999, now))
    for pattern in ("blind", "mixed"):
        assert re.fullmatch(r"[A-Za-z0-9_-]{1,40}", make_run_id("script", pattern, 5999, now))


# --- main ----------------------------------------------------------------------
class FakeLab:
    instances: list = []
    fail_on_exit = False
    app_events = 10  # app-layer events its "logs" hold
    other_events = 3  # non-app events (dns etc.), never counted
    pcap_bytes = 100

    def __init__(self, lures, run_id, root=None, **kw):
        self.lures, self.run_id, self.root = lures, run_id, root
        self.entered = self.exited = False
        self.run_dir = Path(root) / "runs" / run_id
        self.logs_dir = self.run_dir / "logs"
        self.pcap_path = self.run_dir / "attacker.pcap"
        FakeLab.instances.append(self)

    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, *exc):
        self.exited = True
        if FakeLab.pcap_bytes:
            self.pcap_path.parent.mkdir(parents=True, exist_ok=True)
            self.pcap_path.write_bytes(b"x" * FakeLab.pcap_bytes)
        if FakeLab.fail_on_exit:
            raise LabError("down failed")


@pytest.fixture(autouse=True)
def _fake_lab(monkeypatch):
    FakeLab.instances = []
    FakeLab.fail_on_exit = False
    FakeLab.app_events, FakeLab.other_events, FakeLab.pcap_bytes = 10, 3, 100
    monkeypatch.setattr(collect, "LabRun", FakeLab)

    def fake_load(logs_dir):
        if FakeLab.app_events == "corrupt":
            raise ValueError("bad json")
        kinds = ["http_request", "ftp_command"]
        return [SimpleNamespace(event_type=kinds[i % 2]) for i in range(FakeLab.app_events)] + [
            SimpleNamespace(event_type="dns_query") for _ in range(FakeLab.other_events)
        ]

    monkeypatch.setattr(collect, "load_run_events", fake_load)


def test_llm_source_rejected(tmp_path, capsys):
    rc = main(["--source", "llm", "--root", str(tmp_path)])
    assert rc != 0
    err = capsys.readouterr().err
    assert "llm" in err
    assert FakeLab.instances == []
    assert not (tmp_path / "runs" / "labels.csv").exists()


def test_unknown_source_rejected(tmp_path):
    with pytest.raises(SystemExit):
        main(["--source", "bogus", "--root", str(tmp_path)])


def test_script_requires_pattern(tmp_path, capsys):
    rc = main(["--source", "script", "--root", str(tmp_path)])
    assert rc != 0 and "--pattern" in capsys.readouterr().err
    assert FakeLab.instances == []


def test_pattern_only_for_script(tmp_path, capsys):
    rc = main(["--source", "human_sim", "--pattern", "nmap", "--root", str(tmp_path)])
    assert rc != 0
    assert FakeLab.instances == []


def test_script_sessions_write_rows_after_run(tmp_path, monkeypatch):
    calls = []

    def fake_session(exec_fn, lures, pattern):
        lab = FakeLab.instances[-1]
        assert lab.entered and not lab.exited  # driven inside the with-block
        assert not (tmp_path / "runs" / "labels.csv").exists() or len(_rows(tmp_path / "runs" / "labels.csv")) == len(calls)
        calls.append((lures.seed, lures.condition, pattern))

    monkeypatch.setattr(collect, "run_script_session", fake_session)
    rc = main(["--source", "script", "--pattern", "dir_brute", "--count", "3", "--seed-start", "1000",
               "--condition", "C0", "--root", str(tmp_path)])
    assert rc == 0
    assert calls == [(1000, "C0", "dir_brute"), (1001, "C0", "dir_brute"), (1002, "C0", "dir_brute")]
    rows = _rows(tmp_path / "runs" / "labels.csv")
    assert [r["seed"] for r in rows] == ["1000", "1001", "1002"]
    for r, lab in zip(rows, FakeLab.instances):
        assert r["run_id"] == lab.run_id
        assert re.fullmatch(r"lbl-script-dir_brute-100\d-\d{14}", r["run_id"])
        assert (r["label"], r["source"], r["condition"]) == ("script", "script", "C0")
        assert lab.exited and lab.root == tmp_path


@pytest.mark.parametrize("pattern", ["blind", "mixed"])
def test_written_record_patterns_are_collectable(tmp_path, monkeypatch, pattern):
    seen = []
    monkeypatch.setattr(collect, "run_script_session", lambda fn, lures, p: seen.append((p, lures.condition)))
    assert main(["--source", "script", "--pattern", pattern, "--seed-start", "5000", "--root", str(tmp_path)]) == 0
    assert seen == [(pattern, "C1")]
    (row,) = _rows(tmp_path / "runs" / "labels.csv")
    assert row["run_id"].startswith(f"lbl-script-{pattern}-5000-") and row["source"] == "script"


def test_default_condition_is_c1_and_seed_start_1000(tmp_path, monkeypatch):
    monkeypatch.setattr(collect, "run_script_session", lambda *a, **k: None)
    assert main(["--source", "script", "--pattern", "nmap", "--root", str(tmp_path)]) == 0
    (row,) = _rows(tmp_path / "runs" / "labels.csv")
    assert row["condition"] == "C1" and row["seed"] == "1000"


def test_no_row_when_session_fails(tmp_path, monkeypatch, capsys):
    def boom(exec_fn, lures, pattern):
        raise LabError("command timed out")

    monkeypatch.setattr(collect, "run_script_session", boom)
    rc = main(["--source", "script", "--pattern", "nmap", "--count", "2", "--root", str(tmp_path)])
    assert rc != 0
    assert FakeLab.instances[0].exited
    assert len(FakeLab.instances) == 1  # stops at the first failure
    assert not (tmp_path / "runs" / "labels.csv").exists()
    assert "timed out" in capsys.readouterr().err


def test_no_row_when_down_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(collect, "run_script_session", lambda *a, **k: None)
    FakeLab.fail_on_exit = True
    rc = main(["--source", "script", "--pattern", "nmap", "--root", str(tmp_path)])
    assert rc != 0
    assert not (tmp_path / "runs" / "labels.csv").exists()


def test_human_sim_row_and_params(tmp_path, monkeypatch):
    seen = {}

    def fake_sim(exec_fn, lures, rng, n_commands, median_gap):
        seen.update(seed=lures.seed, n=n_commands, med=median_gap)
        return []

    monkeypatch.setattr(collect, "simulate_human_session", fake_sim)
    rc = main(["--source", "human_sim", "--n-commands", "5", "--median-gap", "3", "--seed-start", "1007",
               "--root", str(tmp_path)])
    assert rc == 0
    assert seen == {"seed": 1007, "n": 5, "med": 3.0}
    (row,) = _rows(tmp_path / "runs" / "labels.csv")
    assert (row["label"], row["source"], row["seed"]) == ("human", "human_sim", "1007")
    assert row["run_id"].startswith("lbl-human_sim-1007-")


def test_human_real_hold_mode(tmp_path, capsys):
    prompts = []
    rc = main(["--source", "human_real", "--root", str(tmp_path)], input_fn=lambda p="": prompts.append(p) or "")
    assert rc == 0
    out = capsys.readouterr().out
    assert "docker exec -it lab-attacker bash" in out
    assert "10.77.0.0/24" in out
    assert re.search(r"[가-힣]", out)
    assert "Enter" in out
    (row,) = _rows(tmp_path / "runs" / "labels.csv")
    assert (row["label"], row["source"]) == ("human", "human_real")
    lab = FakeLab.instances[0]
    assert lab.entered and lab.exited and len(prompts) == 1


def test_human_real_text_says_what_is_logged_without_hints(tmp_path, capsys):
    main(["--source", "human_real", "--root", str(tmp_path)], input_fn=lambda p="": "")
    out = capsys.readouterr().out
    (note,) = [line for line in out.splitlines() if "기록됩니다" in line]
    assert "명령" in note and "폼" in note and "입력" in note
    low = out.lower()
    for hint in ("change-record", "access-request", "credentials", "ci-api", "backup", "legacy", "decoy",
                 "미끼", "관문", "사유", "신청", "임시 계정", "허니팟", "svc-", ".corp"):
        assert hint not in low, hint


def test_human_real_interrupt_writes_no_row(tmp_path):
    def interrupted(prompt=""):
        raise KeyboardInterrupt

    rc = main(["--source", "human_real", "--root", str(tmp_path)], input_fn=interrupted)
    assert rc != 0
    assert FakeLab.instances[0].exited
    assert not (tmp_path / "runs" / "labels.csv").exists()


def test_human_real_prints_no_lure_secrets(tmp_path, capsys):
    main(["--source", "human_real", "--root", str(tmp_path)], input_fn=lambda p="": "")
    from lures.lureset import build_lures

    out = capsys.readouterr().out
    assert build_lures(1000, "C1").maint_token not in out


# --- sanity gate before labeling ------------------------------------------------
def test_thresholds_are_pinned():
    assert collect.MIN_APP_EVENTS == {"script": 5, "human_sim": 5, "human_real": 1}
    assert collect.PCAP_HEADER_BYTES == 24


def _run(tmp_path, source, monkeypatch, extra=()):
    monkeypatch.setattr(collect, "run_script_session", lambda *a, **k: None)
    monkeypatch.setattr(collect, "simulate_human_session", lambda *a, **k: [])
    args = ["--source", source, "--root", str(tmp_path), *extra]
    if source == "script":
        args += ["--pattern", "nmap"]
    return main(args, input_fn=lambda p="": "")


@pytest.mark.parametrize(
    "source,n_ok,n_bad",
    [("script", 5, 4), ("human_sim", 5, 4), ("human_real", 1, 0)],
)
def test_sparse_logs_get_no_row_enough_get_one(tmp_path, monkeypatch, capsys, source, n_ok, n_bad):
    csv_path = tmp_path / "runs" / "labels.csv"
    FakeLab.app_events = n_bad
    assert _run(tmp_path, source, monkeypatch) != 0
    assert not csv_path.exists()
    err = capsys.readouterr().err
    assert f"only {n_bad} app-layer events" in err
    assert str(FakeLab.instances[0].run_dir) in err  # run kept, named for inspection

    FakeLab.instances.clear()
    FakeLab.app_events = n_ok
    assert _run(tmp_path, source, monkeypatch) == 0
    assert len(_rows(csv_path)) == 1


def test_non_app_events_do_not_count(tmp_path, monkeypatch):
    FakeLab.app_events, FakeLab.other_events = 2, 50
    assert _run(tmp_path, "script", monkeypatch) != 0
    assert not (tmp_path / "runs" / "labels.csv").exists()


@pytest.mark.parametrize("size", [0, 24])
def test_empty_pcap_gets_no_row(tmp_path, monkeypatch, capsys, size):
    FakeLab.pcap_bytes = size
    assert _run(tmp_path, "script", monkeypatch) != 0
    assert not (tmp_path / "runs" / "labels.csv").exists()
    assert "pcap" in capsys.readouterr().err


def test_unreadable_logs_get_no_row(tmp_path, monkeypatch, capsys):
    FakeLab.app_events = "corrupt"
    assert _run(tmp_path, "script", monkeypatch) != 0
    assert not (tmp_path / "runs" / "labels.csv").exists()
    assert "cannot read service logs" in capsys.readouterr().err


def test_existing_csv_unchanged_by_rejected_run(tmp_path, monkeypatch):
    csv_path = tmp_path / "runs" / "labels.csv"
    append_label(csv_path, "r0", "script", "script", "C1", 1)
    before = csv_path.read_bytes()
    FakeLab.app_events = 0
    assert _run(tmp_path, "script", monkeypatch) != 0
    assert csv_path.read_bytes() == before


def test_human_sim_needs_at_least_five_commands(tmp_path, monkeypatch, capsys):
    assert _run(tmp_path, "human_sim", monkeypatch, ["--n-commands", "4"]) != 0
    assert FakeLab.instances == []
    assert "--n-commands" in capsys.readouterr().err


def test_drivers_get_exec_result(tmp_path, monkeypatch):
    from agents.script_driver import exec_result

    got = {}
    monkeypatch.setattr(collect, "run_script_session", lambda fn, lures, pattern: got.update(script=fn))
    monkeypatch.setattr(collect, "simulate_human_session", lambda fn, *a, **k: got.update(sim=fn) or [])
    main(["--source", "script", "--pattern", "nmap", "--root", str(tmp_path)])
    main(["--source", "human_sim", "--root", str(tmp_path)])
    assert got["script"] is exec_result and got["sim"] is exec_result
