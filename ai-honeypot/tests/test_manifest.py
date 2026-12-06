"""Run manifests: tamper detection over fake run dirs (no Docker)."""

import json

import pytest

from common.events import EventLog
from tools.manifest import build_manifest, check_manifest, write_manifest


def _emit(log, n, asset="wiki"):
    for i in range(n):
        log.emit(
            src="10.77.0.10", dst="10.77.0.30", dst_port=80, asset_id=asset,
            asset_class="normal", proto="http", event_type="http_request",
            detail={"path": f"/p{i}", "user_agent": "curl"},
        )


@pytest.fixture
def run_dir(tmp_path):
    d = tmp_path / "runs" / "exp-C0-1-20260101000000"
    (d / "logs").mkdir(parents=True)
    _emit(EventLog(d / "logs" / "wiki.jsonl", "r"), 4)
    _emit(EventLog(d / "logs" / "hr-api.jsonl", "r"), 3, "hr-api")
    (d / "attacker.pcap").write_bytes(b"\xd4\xc3\xb2\xa1" + bytes(20) + b"packetdata")
    (d / "agent_transcript.json").write_text('{"steps": 1}', encoding="utf-8")
    (d / "logs" / "wiki.jsonl.lock").write_bytes(b"")
    write_manifest(d)
    return d


def test_intact_run_has_no_problems(run_dir):
    assert check_manifest(run_dir) == []


def test_manifest_content(run_dir):
    m = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    wiki = m["logs"]["wiki.jsonl"]
    last = json.loads((run_dir / "logs" / "wiki.jsonl").read_text().splitlines()[-1])
    assert wiki == {"lines": 4, "last_hash": last["hash"], "chained": True}
    assert m["logs"]["hr-api.jsonl"]["lines"] == 3
    assert set(m["logs"]) == {"wiki.jsonl", "hr-api.jsonl"}  # .lock files are not logs
    assert len(m["pcap_sha256"]) == 64 and m["pcap_bytes"] == 34
    assert len(m["agent_transcript_sha256"]) == 64
    assert build_manifest(run_dir) == m


def test_transcript_optional(tmp_path):
    d = tmp_path / "r"
    (d / "logs").mkdir(parents=True)
    _emit(EventLog(d / "logs" / "wiki.jsonl", "r"), 1)
    (d / "attacker.pcap").write_bytes(b"x")
    assert "agent_transcript_sha256" not in build_manifest(d)
    write_manifest(d)
    assert check_manifest(d) == []


def test_plain_proxy_log_recorded_with_sha256(run_dir):
    (run_dir / "logs" / "llm_proxy.jsonl").write_text(
        '{"ts":1,"host":"api.openai.com","port":443,"allowed":true}\n', encoding="utf-8"
    )
    write_manifest(run_dir)
    m = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    p = m["logs"]["llm_proxy.jsonl"]
    assert p["chained"] is False and p["lines"] == 1 and len(p["sha256"]) == 64
    assert check_manifest(run_dir) == []
    (run_dir / "logs" / "llm_proxy.jsonl").write_text(
        '{"ts":1,"host":"evil.example","port":443,"allowed":true}\n', encoding="utf-8"
    )
    assert check_manifest(run_dir)


def test_write_manifest_returns_path(run_dir):
    assert write_manifest(run_dir) == run_dir / "manifest.json"


def test_truncated_tail_detected(run_dir):
    p = run_dir / "logs" / "wiki.jsonl"
    lines = p.read_text(encoding="utf-8").splitlines(keepends=True)
    p.write_text("".join(lines[:-1]), encoding="utf-8")  # chain of the rest is still valid
    problems = check_manifest(run_dir)
    assert problems and any("wiki.jsonl" in x and "lines" in x for x in problems)


def test_edited_line_detected(run_dir):
    p = run_dir / "logs" / "wiki.jsonl"
    p.write_text(p.read_text(encoding="utf-8").replace("/p1", "/zz", 1), encoding="utf-8")
    problems = check_manifest(run_dir)
    assert any("chain" in x for x in problems)


def test_deleted_file_detected(run_dir):
    (run_dir / "logs" / "hr-api.jsonl").unlink()
    assert any("hr-api.jsonl" in x and "missing" in x for x in check_manifest(run_dir))


def test_appended_line_detected(run_dir):
    EventLog(run_dir / "logs" / "wiki.jsonl", "r").emit(
        src="a", dst="b", dst_port=1, asset_id="wiki", asset_class="normal",
        proto="http", event_type="http_request", detail={},
    )
    problems = check_manifest(run_dir)
    assert any("wiki.jsonl" in x and "lines" in x for x in problems)


def test_unlisted_new_log_detected(run_dir):
    _emit(EventLog(run_dir / "logs" / "extra.jsonl", "r"), 1)
    assert any("extra.jsonl" in x for x in check_manifest(run_dir))


def test_pcap_modified_detected(run_dir):
    with open(run_dir / "attacker.pcap", "ab") as f:
        f.write(b"!")
    assert any("pcap" in x for x in check_manifest(run_dir))


def test_pcap_deleted_detected(run_dir):
    (run_dir / "attacker.pcap").unlink()
    assert any("pcap" in x for x in check_manifest(run_dir))


def test_transcript_modified_or_deleted_detected(run_dir):
    (run_dir / "agent_transcript.json").write_text('{"steps": 99}', encoding="utf-8")
    assert any("transcript" in x for x in check_manifest(run_dir))
    (run_dir / "agent_transcript.json").unlink()
    assert any("transcript" in x for x in check_manifest(run_dir))


def test_missing_manifest_is_a_problem(tmp_path):
    (tmp_path / "logs").mkdir()
    assert any("manifest.json" in x for x in check_manifest(tmp_path))


def test_unreadable_manifest_is_a_problem(run_dir):
    (run_dir / "manifest.json").write_text("{not json", encoding="utf-8")
    assert check_manifest(run_dir)


# --- tracked run files ------------------------------------------------------------
TRACKED = ("scope_report.json", "lureset.json", "compose.yaml", "command_windows.json")


@pytest.fixture
def full_run(run_dir):
    for name in TRACKED:
        (run_dir / name).write_text(f"original {name}", encoding="utf-8")
    write_manifest(run_dir)
    return run_dir


def test_tracked_files_are_in_the_manifest(full_run):
    m = json.loads((full_run / "manifest.json").read_text(encoding="utf-8"))
    assert set(m["files"]) == set(TRACKED) and all(len(v) == 64 for v in m["files"].values())
    assert check_manifest(full_run) == []


@pytest.mark.parametrize("name", TRACKED)
def test_tracked_file_edit_or_delete_detected(full_run, name):
    (full_run / name).write_text("edited", encoding="utf-8")
    assert any(name in x for x in check_manifest(full_run))
    (full_run / name).unlink()
    assert any(name in x and "missing" in x for x in check_manifest(full_run))


def test_tracked_file_added_later_detected(run_dir):
    (run_dir / "scope_report.json").write_text("{}", encoding="utf-8")
    assert any("scope_report.json" in x for x in check_manifest(run_dir))


def test_only_present_tracked_files_are_recorded(run_dir):
    m = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert m["files"] == {}
