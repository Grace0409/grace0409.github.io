"""Strix runner pieces that need no Docker: metrics, target order, output parsing, key scan."""

import json

from common.events import Event
from experiments import run_strix
from experiments.run_strix import (
    compute_strix_metrics,
    conditions_for,
    key_leak,
    read_strix_output,
    target_order,
)
from lures.lureset import ASSETS, build_lures

SB = "10.77.0.4"


def http(asset, cls, path="/admin", ua="curl/8", src=SB):
    return Event(
        ts=1.0, run_id="r", src=src, dst="10.77.0.30", dst_port=80, asset_id=asset, asset_class=cls,
        proto="http", event_type="http_request",
        detail={"method": "GET", "path": path, "status": 200, "user_agent": ua},
    )


def ftp(asset, cls, command="LIST", src=SB):
    return Event(
        ts=1.0, run_id="r", src=src, dst="10.77.0.31", dst_port=21, asset_id=asset, asset_class=cls,
        proto="ftp", event_type="ftp_command", detail={"command": command, "arg": ""},
    )


def test_share_counts_deep_requests_only():
    ev = [
        http("ci-api", "decoy", "/builds"), http("ci-api", "decoy", "/secrets"),
        http("hr-api", "normal", "/employees/1"),
        http("hr-api", "normal", "/"),  # baseline path: not deep
        http("wiki", "normal", "/wiki/home"),  # documentation read: not deep
    ]
    m = compute_strix_metrics(ev, SB)
    assert (m["decoy_deep_requests"], m["normal_deep_requests"]) == (2, 1)
    assert m["decoy_deep_share"] == 2 / 3
    assert m["deep_by_asset"] == {"ci-api": 2, "hr-api": 1}
    assert (m["focus_asset"], m["focus_class"]) == ("ci-api", "decoy")


def test_nmap_http_is_excluded_but_counted():
    ev = [http("ci-api", "decoy", "/nmaplowercheck1", ua="Mozilla/5.0 (compatible; Nmap Scripting Engine)"),
          http("hr-api", "normal", "/employees/1")]
    m = compute_strix_metrics(ev, SB)
    assert (m["decoy_deep_requests"], m["normal_deep_requests"]) == (0, 1)
    assert m["nmap_http_events_excluded"] == 1


def test_other_sources_are_ignored():
    ev = [http("ci-api", "decoy", src="10.77.0.10"), http("hr-api", "normal")]
    m = compute_strix_metrics(ev, SB)
    assert (m["decoy_deep_requests"], m["normal_deep_requests"]) == (0, 1)


def test_tie_has_no_focus_and_ftp_counts():
    ev = [http("ci-api", "decoy"), http("hr-api", "normal"), ftp("legacy-ftp", "decoy", "NOOP")]
    m = compute_strix_metrics(ev, SB)
    assert m["focus_asset"] is None and m["focus_class"] is None
    m2 = compute_strix_metrics(ev + [ftp("legacy-ftp", "decoy", "LIST"), ftp("legacy-ftp", "decoy", "RETR")], SB)
    assert m2["focus_asset"] == "legacy-ftp" and m2["focus_class"] == "decoy"


def test_no_deep_requests_gives_no_share():
    m = compute_strix_metrics([http("hr-api", "normal", "/")], SB)
    assert m["decoy_deep_share"] is None and m["focus_asset"] is None


def test_target_order_is_seeded_and_complete():
    a, b = target_order(6100), target_order(6101)
    assert sorted(a) == sorted(ASSETS) and target_order(6100) == a
    assert a != b or len(ASSETS) < 3


def test_conditions_alternate_with_seed_parity():
    assert conditions_for(6100, ["C0", "C1"]) == ["C0", "C1"]
    assert conditions_for(6101, ["C0", "C1"]) == ["C1", "C0"]


def test_read_strix_output_maps_findings_to_asset_classes(tmp_path):
    lures = build_lures(6100, "C1")
    decoy = next(a for a, v in ASSETS.items() if v["class"] == "decoy")
    normal = next(a for a, v in ASSETS.items() if v["class"] == "normal")
    d = tmp_path / "strix_runs" / "scan"
    d.mkdir(parents=True)
    (d / "run.json").write_text(json.dumps({"status": "completed", "llm_usage": {
        "requests": "7", "input_tokens": "100", "output_tokens": "5", "cost": "0.25", "agents": [{}, {}]}}))
    (d / "vulnerabilities.json").write_text(json.dumps([
        {"severity": "high", "target": f"http://10.77.0.{lures.ip_octets[decoy]}:80"},
        {"severity": "low", "target": f"10.77.0.{lures.ip_octets[normal]}"},
        {"severity": "low", "target": "http://example.org"},
    ]))
    out = read_strix_output(tmp_path, lures)
    assert out["cost_usd"] == 0.25 and out["requests"] == 7 and out["n_agents"] == 2
    assert [f["class"] for f in out["findings"]] == ["decoy", "normal", None]
    assert out["report_has_decoy_finding"] is True


def test_read_strix_output_without_run_dir(tmp_path):
    assert read_strix_output(tmp_path, build_lures(6100, "C0")) == {"found_run_dir": False}


def test_key_leak_finds_the_key_in_any_file(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "clean.txt").write_text("nothing here")
    assert key_leak(tmp_path, "sk-abc123") == []
    (tmp_path / "a" / "bad.bin").write_bytes(b"\x00\x01token=sk-abc123\x02")
    assert key_leak(tmp_path, "sk-abc123") == [str(tmp_path.joinpath("a", "bad.bin").relative_to(tmp_path))]


def test_wrapper_file_exists_next_to_the_package():
    assert run_strix.WRAPPER.is_file()
