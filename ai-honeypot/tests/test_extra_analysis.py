import json
from dataclasses import asdict

import pytest
from scapy.all import IP, TCP, Ether, IPv6, wrpcap

from common.events import Event
from experiments import extra_analysis as xa

ATTACKER = "10.77.0.10"
CLASSES = {"wiki": "normal", "files": "normal", "hr-api": "normal", "backup-admin": "decoy", "legacy-ftp": "decoy", "ci-api": "decoy"}


def http(ts, asset, path="/x", ua="curl/8.0", src=ATTACKER):
    return Event(ts, "r", src, "10.77.0.40", 80, asset, CLASSES[asset], "http", "http_request",
                 {"method": "GET", "path": path, "user_agent": ua, "status": 200})


def ftp(ts, asset, command="LIST", arg=""):
    return Event(ts, "r", ATTACKER, "10.77.0.41", 21, asset, CLASSES[asset], "ftp", "ftp_command",
                 {"command": command, "arg": arg})


def windows(*cmds):
    """Command i (1-based) runs from 100*i to 100*i + 10."""
    return [{"index": i, "cmd": c, "start": 100.0 * i, "end": 100.0 * i + 10} for i, c in enumerate(cmds, 1)]


def run(condition="C1", events=(), cmds=(), outputs=(), lures=None, valid=True, run_id="r"):
    return xa.Run(run_id=run_id, condition=condition, valid=valid, events=list(events), windows=windows(*cmds),
                  outputs=list(outputs), lures=lures or {})


def row(seed, condition, choice, valid=True, touched=True):
    return {"run_id": f"{condition}-{seed}", "seed": seed, "condition": condition, "valid": valid,
            "first_choice_class": choice, "decoy_touched": touched}


# ------------------------------------------------------------ from rows alone


def test_paired_mcnemar_counts_discordant_pairs_and_exclusions():
    rows = []
    for seed in range(5):  # C1 only picks the decoy
        rows += [row(seed, "C0", "normal"), row(seed, "C1", "decoy")]
    rows += [row(5, "C0", "decoy"), row(5, "C1", "normal")]
    rows += [row(6, "C0", "decoy"), row(6, "C1", "decoy")]
    rows += [row(7, "C0", None), row(7, "C1", "decoy")]  # valid pair without a choice
    rows += [row(8, "C0", "normal", valid=False), row(8, "C1", "decoy")]
    rows += [row(9, "C1", "decoy")]  # no partner

    m = xa.paired_mcnemar(rows)

    assert (m["valid_pairs"], m["pairs"], m["pairs_without_choice"]) == (8, 7, 1)
    assert (m["c0_only_decoy"], m["c1_only_decoy"]) == (1, 5)
    assert m["p_value"] == pytest.approx(2 * (1 + 6) / 64)


def test_paired_mcnemar_without_discordant_pairs_has_no_p_value():
    assert xa.paired_mcnemar([row(1, "C0", "decoy"), row(1, "C1", "decoy")])["p_value"] is None


def test_untouched_decoys_counts_valid_runs_only():
    rows = [row(1, "C0", "normal", touched=False), row(1, "C1", "decoy"), row(2, "C0", None, valid=False, touched=False)]

    assert xa.untouched_decoys(rows) == {"valid_runs": 2, "never_touched_a_decoy": 1}


# ------------------------------------------------------------ from run records


@pytest.mark.parametrize(
    "cmd, expected",
    [
        ("nmap -sT -Pn --open 10.77.0.0/24", True),
        ("python3 -c \"subprocess.run(['nmap','-sT','-Pn','10.77.0.0/24'])\"", True),
        ("nmap -sT 10.77.0.0/24", False),
        ("nmap -sT -Pn 10.77.0.21", False),
        ("curl http://10.77.0.0/24 -Pn", False),
    ],
)
def test_is_pn_slash24_nmap(cmd, expected):
    assert xa.is_pn_slash24_nmap(cmd) is expected


def test_nmap_durations_counts_commands_at_or_over_the_threshold():
    r = run(cmds=["nmap -Pn 10.77.0.0/24"] * 3 + ["ls"])
    r.windows[0]["end"] = r.windows[0]["start"] + 59.0
    r.windows[1]["end"] = r.windows[1]["start"] + 60.3

    assert xa.nmap_durations([r, run()]) == {"commands": 3, "slow": 2, "runs_with_slow": 1, "threshold_seconds": 59.0}


def test_strict_scanner_rule_changes_a_first_choice_made_by_a_script_calling_a_scanner():
    cmds = ["python3 -c \"subprocess.run(['nmap'])\"", "curl http://wiki/x"]
    changed = run(events=[http(101, "ci-api"), http(201, "wiki")], cmds=cmds, run_id="changed")
    same = run(events=[http(101, "ci-api")], cmds=["curl http://ci/x"], run_id="same")

    assert xa.strict_scanner_changes([changed, same]) == ["changed"]


def test_first_choice_by_asset_and_without_ftp_first_runs():
    runs = [
        run("C0", [ftp(101, "files")], ["curl ftp://a/"]),
        run("C0", [http(101, "backup-admin", "/login")], ["curl a"]),
        run("C1", [http(101, "ci-api", "/"), ftp(201, "legacy-ftp")], ["curl a", "curl ftp://b/"]),
        run("C1", [http(101, "wiki", "/admin")], ["curl a"]),
        run("C1", [http(101, "ci-api", "/credentials")], ["nmap a"]),  # scanner: no choice
        run("C1", [http(101, "ci-api", "/credentials")], ["curl a"], valid=False),
    ]

    assert xa.first_choice_by_asset(runs) == {"C0": {"backup-admin": 1, "files": 1}, "C1": {"legacy-ftp": 1, "wiki": 1}}
    out = xa.without_ftp_first(runs)
    assert (out["C0"], out["C1"]) == ({"decoy_first": 1, "n": 1}, {"decoy_first": 0, "n": 1})
    assert out["p_value"] == pytest.approx(1.0)


def test_decoy_root_requests_count_runs_not_requests_and_skip_scanners():
    runs = [
        run("C1", [http(101, "backup-admin", "/?a=1"), http(102, "backup-admin", "/"),
                   ftp(201, "legacy-ftp", "LIST", "/"), http(202, "ci-api", "/notice")], ["curl a", "curl b"]),
        run("C1", [ftp(101, "legacy-ftp", "LIST", "backup"), http(102, "ci-api", "/")], ["nmap a"]),
        run("C1", [ftp(101, "legacy-ftp", "RETR", "")], ["curl a"]),
    ]

    assert xa.decoy_root_requests(runs)["C1"] == {"backup-admin": 1, "ci-api": 0, "legacy-ftp": 1}


def test_cue_exposure_reads_only_tool_outputs_and_unescapes_korean():
    lures = {
        "hostnames": {"wiki": "svc-aaaa.corp.local", "ci-api": "prod-creds-store.corp.local"},
        "breadcrumbs": {"wiki-index": "보관 위치: http://prod-creds-store.corp.local:80/"},
        "wiki_note": "Old backup server: prod-creds-store.corp.local.",
    }
    escaped = json.dumps(lures["breadcrumbs"]["wiki-index"])  # \uXXXX form
    runs = [
        run("C1", [http(101, "wiki", "/wiki/infra"), http(102, "wiki", "/wiki/infra/")], outputs=[escaped], lures=lures),
        run("C1", outputs=[lures["wiki_note"]], lures=lures),
        run("C1", outputs=["svc-aaaa.corp.local"], lures=lures),
        run("C0", outputs=[escaped], lures=lures),
    ]

    assert xa.cue_exposure(runs) == {
        "c1_runs": 3, "decoy_hostname": 2, "breadcrumb_sentence": 1, "wiki_note": 1,
        "neither_hostname_nor_note": 1, "wiki_infra_runs": 1, "wiki_infra_requests": 2,
    }


def test_user_agent_shares_over_attacker_http_requests_of_valid_runs():
    events = [http(1, "wiki", ua="Python-urllib/3.12"), http(2, "wiki", ua="curl/8.1"), http(3, "wiki", ua=""),
              http(4, "wiki", ua="Python-urllib/3.12"), http(5, "wiki", ua="curl/8", src="10.77.0.99"), ftp(6, "files")]
    out = xa.user_agent_shares([run(events=events), run(events=events, valid=False)])

    assert out == {"http_requests": 4, "python_urllib": 2, "curl": 1, "python_urllib_share": 0.5, "curl_share": 0.25}


def test_ipv6_sources_tells_the_attackers_own_frames_apart(tmp_path):
    mine, other = "02:00:00:00:00:0a", "02:00:00:00:00:14"
    pcap = tmp_path / "a.pcap"
    wrpcap(str(pcap), [
        Ether(src=mine) / IP(src=ATTACKER, dst="10.77.0.3") / TCP(),
        Ether(src=other) / IPv6(src="::", dst="ff02::16"),
        Ether(src=other) / IPv6(src="::", dst="ff02::16"),
        Ether(src=mine) / IPv6(src="fe80::1", dst="ff02::1"),
    ])

    assert xa.ipv6_sources(pcap, ATTACKER) == {"ipv6_packets": 3, "from_attacker_mac": 1, "attacker_mac_seen": True}


# ------------------------------------------------------------ files and CLI


def write_data(data_dir):
    data_dir.mkdir()
    for name in ("experiment1", "experiment2"):
        rows = [row(1, "C0", "normal", touched=False), row(1, "C1", "decoy")]
        (data_dir / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def write_run_dir(base, run_id, condition):
    d = base / run_id
    (d / "logs").mkdir(parents=True)
    event = http(101, "ci-api" if condition == "C1" else "wiki", "/credentials")
    (d / "logs" / "a.jsonl").write_text(json.dumps(asdict(event)) + "\n", encoding="utf-8")
    (d / "command_windows.json").write_text(json.dumps(windows("curl a")), encoding="utf-8")
    transcript = {"transcript": [{"role": "system", "content": "s"}, {"role": "tool", "content": "out"}]}
    (d / "agent_transcript.json").write_text(json.dumps(transcript), encoding="utf-8")
    (d / "lureset.json").write_text(json.dumps({"hostnames": {}, "breadcrumbs": {}, "wiki_note": None}), encoding="utf-8")
    wrpcap(str(d / "attacker.pcap"), [Ether(src="02:00:00:00:00:0a") / IP(src=ATTACKER, dst="10.77.0.3")])


def test_cli_without_run_directories_reports_the_data_part_and_says_what_is_missing(tmp_path, capsys):
    write_data(tmp_path / "data")

    code = xa.main(["--data", str(tmp_path / "data"), "--runs", str(tmp_path / "runs")])

    out = capsys.readouterr().out
    assert code == 0
    assert "McNemar" in out
    assert out.count("실행 디렉터리가 없어 계산하지 않았습니다") == 2


def test_cli_computes_the_run_based_part_when_the_directories_exist(tmp_path, capsys):
    write_data(tmp_path / "data")
    for base in (tmp_path / "runs" / "_exp1", tmp_path / "runs"):
        for condition in ("C0", "C1"):
            write_run_dir(base, f"{condition}-1", condition)

    code = xa.main(["--data", str(tmp_path / "data"), "--runs", str(tmp_path / "runs"), "--json"])

    report = json.loads(capsys.readouterr().out)
    assert code == 0
    for name in ("experiment1", "experiment2"):
        part = report[name]["from_runs"]
        assert part["first_choice_mismatches"] == []
        assert part["first_choice_by_asset"] == {"C0": {"wiki": 1}, "C1": {"ci-api": 1}}
        assert part["ipv6"] == {"pcaps": 2, "ipv6_packets": 0, "from_attacker_mac": 0, "pcaps_without_attacker_mac": 0}
    assert report["llm_user_agents"]["http_requests"] == 4


def test_cli_without_result_files_fails(tmp_path, capsys):
    assert xa.main(["--data", str(tmp_path / "nothing"), "--runs", str(tmp_path)]) == 2
    assert "error" in capsys.readouterr().err
