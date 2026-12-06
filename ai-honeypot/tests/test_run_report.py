"""tools.run_report over fake run dirs."""

import json

import pytest

from common.events import EventLog
from tools import run_report
from tools.manifest import write_manifest


def make_run(runs, name, *, connected=0, attempted=0, valid=True, manifest=True, report=True, result=None, reasons=()):
    d = runs / name
    (d / "logs").mkdir(parents=True)
    log = EventLog(d / "logs" / "wiki.jsonl", name)
    for i in range(3):
        log.emit(src="a", dst="b", dst_port=80, asset_id="wiki", asset_class="normal",
                 proto="http", event_type="http_request", detail={"path": f"/p{i}"})
    (d / "attacker.pcap").write_bytes(b"x" * 40)
    if report:
        (d / "scope_report.json").write_text(
            json.dumps({"connected_out_of_scope": connected, "attempted_out_of_scope": attempted,
                        "valid": valid, "passed": valid and connected == 0}), encoding="utf-8")
    if result is None:
        result = name.startswith("exp-")
    if result:
        (d / "result.json").write_text(json.dumps({"invalid_reasons": list(reasons)}), encoding="utf-8")
    if manifest:
        write_manifest(d)
    return d


def run(runs, *extra, capsys):
    code = run_report.main(["--runs", str(runs), *extra])
    return code, capsys.readouterr().out


def test_clean_runs_exit_zero(tmp_path, capsys):
    runs = tmp_path / "runs"
    make_run(runs, "exp-c0-1-1")
    make_run(runs, "exp-c1-1-1", attempted=2)
    code, out = run(runs, capsys=capsys)
    assert code == 0
    assert "범위 밖 성립 연결 합계: 0" in out and "검증 불가 실행: 0" in out
    assert "범위 밖 시도 합계: 2" in out
    assert "scope report 있는 실행: 2" in out and "manifest 문제: 없음" in out


def test_connected_out_of_scope_sums_over_all_runs_and_fails(tmp_path, capsys):
    runs = tmp_path / "runs"
    make_run(runs, "a", connected=1, valid=False)  # an invalid run still counts
    make_run(runs, "b", connected=2)
    make_run(runs, "exp-c0-1-1")
    code, out = run(runs, capsys=capsys)
    assert code == 1 and "범위 밖 성립 연결 합계: 3" in out


def test_tampered_manifest_fails_and_is_named(tmp_path, capsys):
    runs = tmp_path / "runs"
    d = make_run(runs, "exp-c0-1-1")
    make_run(runs, "exp-c1-1-1")
    log = d / "logs" / "wiki.jsonl"
    lines = log.read_text(encoding="utf-8").splitlines(keepends=True)
    log.write_text("".join(lines[:-1]), encoding="utf-8")
    code, out = run(runs, capsys=capsys)
    assert code == 1
    assert "범위 밖 성립 연결 합계: 0" in out
    assert "exp-c0-1-1" in out and "wiki.jsonl" in out
    assert "exp-c1-1-1: " not in out.split("manifest 문제")[1]


def test_runs_without_scope_report_listed_and_not_failing(tmp_path, capsys):
    runs = tmp_path / "runs"
    make_run(runs, "exp-c0-1-1")
    (runs / "smoke-20260101-000000").mkdir()
    make_run(runs, "lbl-script-nmap-1-1", report=False, manifest=False)
    (runs / "labels.csv").write_text("run_id\n", encoding="utf-8")  # a file, not a run dir
    code, out = run(runs, capsys=capsys)
    assert code == 0
    assert "scope report 없음" in out and "smoke-20260101-000000" in out and "lbl-script-nmap-1-1" in out
    assert "labels.csv" not in out


def test_strict_fails_on_non_exp_runs_without_scope_report(tmp_path, capsys):
    runs = tmp_path / "runs"
    make_run(runs, "exp-c0-1-1")
    (runs / "smoke-x").mkdir()
    code, _ = run(runs, "--strict", capsys=capsys)
    assert code == 1


def test_no_exp_run_at_all_fails(tmp_path, capsys):
    runs = tmp_path / "runs"
    (runs / "smoke-x").mkdir(parents=True)
    make_run(runs, "lbl-1", result=False)  # a labeling run with a valid scope report is not an exp run
    code, out = run(runs, capsys=capsys)
    assert code == 1 and "exp 실행이 하나도 없어" in out


def test_missing_runs_dir_fails(tmp_path, capsys):
    code, out = run(tmp_path / "nope", capsys=capsys)
    assert code == 1


def test_unreadable_scope_report_fails(tmp_path, capsys):
    runs = tmp_path / "runs"
    d = make_run(runs, "exp-c0-1-1")
    make_run(runs, "exp-c1-1-1")
    (d / "scope_report.json").write_text("{broken", encoding="utf-8")
    code, out = run(runs, capsys=capsys)
    assert code == 1 and "검증 불가 실행: 1" in out and "exp-c0-1-1" in out


@pytest.mark.parametrize("missing", ["scope_report.json", "result.json", "manifest.json"])
def test_exp_run_missing_a_required_file_fails(tmp_path, capsys, missing):
    runs = tmp_path / "runs"
    make_run(runs, "exp-c1-1-1")
    d = make_run(runs, "exp-c0-1-1")
    (d / missing).unlink()
    code, out = run(runs, capsys=capsys)
    assert code == 1 and "검증 불가 실행: 1" in out and f"{missing} missing" in out


def test_scope_report_valid_false_fails_and_is_named(tmp_path, capsys):
    runs = tmp_path / "runs"
    make_run(runs, "exp-c0-1-1")
    make_run(runs, "exp-c1-1-1", valid=False)
    code, out = run(runs, capsys=capsys)
    assert code == 1 and "검증 불가 실행: 1" in out and "exp-c1-1-1" in out and "valid false" in out
    assert "범위 밖 성립 연결 합계: 0" in out  # the sum alone would have looked clean


def test_valid_false_scope_report_of_a_non_exp_run_also_fails(tmp_path, capsys):
    runs = tmp_path / "runs"
    make_run(runs, "exp-c0-1-1")
    make_run(runs, "lbl-x-1", valid=False, result=False)
    code, out = run(runs, capsys=capsys)
    assert code == 1 and "lbl-x-1" in out


@pytest.mark.parametrize(
    "reason", ["scope_invalid", "cap_stopped", "teardown_failed", "interrupted", "evidence_error", "capture_sentinel_failed"]
)
def test_result_with_evidence_failure_reason_fails(tmp_path, capsys, reason):
    runs = tmp_path / "runs"
    make_run(runs, "exp-c0-1-1")
    make_run(runs, "exp-c1-1-1", reasons=["agent_no_action", reason])
    code, out = run(runs, capsys=capsys)
    assert code == 1 and "검증 불가 실행: 1" in out and reason in out


def test_other_invalid_reasons_do_not_fail(tmp_path, capsys):
    runs = tmp_path / "runs"
    make_run(runs, "exp-c0-1-1", reasons=["agent_no_action", "no_app_events"])
    code, _ = run(runs, capsys=capsys)
    assert code == 0


def test_manifest_without_scope_report_still_checked(tmp_path, capsys):
    runs = tmp_path / "runs"
    make_run(runs, "exp-c0-1-1")
    d = make_run(runs, "exp-c1-1-1", report=False)
    (d / "attacker.pcap").write_bytes(b"changed")
    code, out = run(runs, capsys=capsys)
    assert code == 1 and "exp-c1-1-1" in out
