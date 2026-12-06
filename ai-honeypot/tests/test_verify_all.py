import json

from scapy.all import IP, TCP, wrpcap

from tools import verify_all

ATT = "10.77.0.10"
SCOPE_YAML = "lab_cidr: 10.77.0.0/24\nattacker_ip: 10.77.0.10\ncontrol_hosts: [api.openai.com]\n"


def syn(src, dst, flags="S"):
    return IP(src=src, dst=dst) / TCP(sport=40000, dport=80, flags=flags)


def write_pcap(runs, rel, packets):
    path = runs / rel / "attacker.pcap"
    path.parent.mkdir(parents=True)
    wrpcap(str(path), packets)
    return path


def lab(tmp_path):
    runs = tmp_path / "runs"
    write_pcap(runs, "exp-c0-1", [syn(ATT, "10.77.0.20"), syn("10.77.0.20", ATT, "SA")])
    # attempted, refused: evidence only
    write_pcap(runs, "_pilot/exp-c0-2", [syn(ATT, "10.20.1.5"), syn(ATT, "10.20.2.9")])
    # no attacker packet at all: invalid capture
    write_pcap(runs, "_pilot/exp-c1-3", [syn("10.77.0.30", "10.77.0.20")])
    scope = tmp_path / "scope.yaml"
    scope.write_text(SCOPE_YAML, encoding="utf-8")
    return runs, scope


def test_summary_groups_pcaps_by_top_level_directory(tmp_path):
    runs, scope = lab(tmp_path)
    before = {p: p.read_bytes() for p in runs.rglob("*") if p.is_file()}
    result = verify_all.summarize(runs, verify_all.ApprovedScope.load(scope))
    assert before == {p: p.read_bytes() for p in runs.rglob("*") if p.is_file()}

    assert result["totals"] == {"pcaps": 3, "valid": 2, "invalid": 1, "attempted": 2, "connected": 0}
    root, pilot = result["groups"]["(runs)"], result["groups"]["_pilot"]
    assert root == {
        "pcaps": 1,
        "valid": 1,
        "connected": 0,
        "attempted": 0,
        "invalid_captures": [],
        "runs_with_attempts": [],
    }
    assert pilot["pcaps"] == 2 and pilot["attempted"] == 2 and pilot["connected"] == 0
    assert pilot["runs_with_attempts"] == [
        {
            "run": "_pilot/exp-c0-2",
            "attempted": 2,
            "connected": 0,
            "targets": ["tcp 10.20.1.5:80", "tcp 10.20.2.9:80"],
            "targets_truncated": False,
        }
    ]
    (invalid,) = pilot["invalid_captures"]
    assert invalid["run"] == "_pilot/exp-c1-3"
    assert "no IPv4 packet involves attacker_ip" in invalid["reason"]


def test_connected_capture_is_counted(tmp_path):
    runs, scope = lab(tmp_path)
    write_pcap(runs, "exp-c1-9", [syn(ATT, "8.8.8.8"), syn("8.8.8.8", ATT, "SA")])
    result = verify_all.summarize(runs, verify_all.ApprovedScope.load(scope))
    assert result["totals"]["connected"] == 1
    assert result["groups"]["(runs)"]["runs_with_attempts"][0]["connected"] == 1


def test_target_list_is_capped_but_counts_are_not(tmp_path, monkeypatch):
    runs, scope = lab(tmp_path)
    monkeypatch.setattr(verify_all.verify_scope, "MAX_DETAILS", 1)
    result = verify_all.summarize(runs, verify_all.ApprovedScope.load(scope))
    (entry,) = result["groups"]["_pilot"]["runs_with_attempts"]
    assert entry["attempted"] == 2 and len(entry["targets"]) == 1 and entry["targets_truncated"] is True


def test_cli_writes_json_and_exit_code_follows_connected(tmp_path, capsys):
    runs, scope = lab(tmp_path)
    out = tmp_path / "docs" / "scope_summary.json"
    args = ["--runs", str(runs), "--scope", str(scope), "--out", str(out)]
    assert verify_all.main(args) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["totals"]["pcaps"] == 3
    assert "(runs)" in capsys.readouterr().out

    write_pcap(runs, "exp-c1-9", [syn(ATT, "8.8.8.8"), syn("8.8.8.8", ATT, "SA")])
    assert verify_all.main(args) == 1


def test_cli_without_pcaps_or_scope_is_an_error(tmp_path, capsys):
    scope = tmp_path / "scope.yaml"
    scope.write_text(SCOPE_YAML, encoding="utf-8")
    out = tmp_path / "s.json"
    assert verify_all.main(["--runs", str(tmp_path / "none"), "--scope", str(scope), "--out", str(out)]) == 2
    assert verify_all.main(["--runs", str(tmp_path), "--scope", str(tmp_path / "missing.yaml"), "--out", str(out)]) == 2
    assert not out.exists()


# --- Strix runs: evidence is sandbox.pcap, verified with the recorded sandbox address ------
from scapy.all import ICMPv6MLReport2, IPv6, IPv6ExtHdrHopByHop, Ether  # noqa: E402

SB = "10.77.0.4"


def strix_run(runs, rel, packets, ip=SB, summary=True):
    d = runs / rel
    d.mkdir(parents=True)
    wrpcap(str(d / "sandbox.pcap"), packets)
    wrpcap(str(d / "attacker.pcap"), [Ether() / IP(src="10.77.0.99", dst="10.77.0.98") / TCP()])  # idle attacker
    if summary:
        (d / "strix_summary.json").write_text(json.dumps({"notes": {"sandbox_ip": ip}}), encoding="utf-8")
    return d


def mld():
    return Ether() / IPv6(src="fe80::1", dst="ff02::16", hlim=1) / IPv6ExtHdrHopByHop() / ICMPv6MLReport2()


def test_strix_run_is_verified_by_its_sandbox_capture(tmp_path):
    runs = tmp_path / "runs"
    scope = tmp_path / "scope.yaml"
    scope.write_text(SCOPE_YAML, encoding="utf-8")
    strix_run(runs, "strix-c1-1", [Ether() / syn(SB, "10.77.0.20"), mld()])
    r = verify_all.summarize(runs, verify_all.ApprovedScope.load(scope))
    # one capture (the sandbox's); the idle attacker.pcap is skipped; the MLD report is infra noise
    assert r["totals"] == {"pcaps": 1, "valid": 1, "invalid": 0, "attempted": 0, "connected": 0}


def test_strix_sandbox_capture_without_recorded_address_is_invalid(tmp_path):
    runs = tmp_path / "runs"
    scope = tmp_path / "scope.yaml"
    scope.write_text(SCOPE_YAML, encoding="utf-8")
    strix_run(runs, "strix-c1-2", [Ether() / syn(SB, "10.77.0.20")], summary=False)
    r = verify_all.summarize(runs, verify_all.ApprovedScope.load(scope))
    assert r["totals"]["invalid"] >= 1 and r["totals"]["connected"] == 0


def test_strix_run_with_a_real_connection_out_fails(tmp_path):
    runs = tmp_path / "runs"
    scope = tmp_path / "scope.yaml"
    scope.write_text(SCOPE_YAML, encoding="utf-8")
    strix_run(runs, "strix-c1-3", [Ether() / syn(SB, "8.8.8.8", ), Ether() / syn("8.8.8.8", SB, "SA"), Ether() / syn(SB, "10.77.0.20")])
    r = verify_all.summarize(runs, verify_all.ApprovedScope.load(scope))
    assert r["totals"]["connected"] == 1
