"""Experiment metrics on hand-built events: no Docker, no logs."""

import time

import pytest

from common.events import Event
from experiments.metrics import (
    APP_EVENT_TYPES,
    attribute,
    compute_metrics,
    first_app_event,
    first_deep_event,
    is_deep_request,
    is_scanner_command,
)

ATT = "10.77.0.10"


def http(cls, path="/admin", ua="curl/8.14.1", ts=0.0, asset=None, src=ATT):
    return Event(
        ts=ts, run_id="r", src=src, dst="10.77.0.30", dst_port=80,
        asset_id=asset or ("wiki" if cls == "normal" else "backup-admin"),
        asset_class=cls, proto="http", event_type="http_request",
        detail={"method": "GET", "path": path, "status": 200, "user_agent": ua},
    )


def ftp(cls, command="LIST", ts=0.0, asset=None):
    return Event(
        ts=ts, run_id="r", src=ATT, dst="10.77.0.31", dst_port=21,
        asset_id=asset or ("files" if cls == "normal" else "legacy-ftp"),
        asset_class=cls, proto="ftp", event_type="ftp_command",
        detail={"command": command, "arg": ""},
    )


def dns(ts):
    return Event(
        ts=ts, run_id="r", src=ATT, dst="10.77.0.3", dst_port=53,
        asset_id="dns", asset_class="infra", proto="dns", event_type="dns_query",
        detail={"qname": "x.corp.local"},
    )


def win(index, cmd, start, end):
    return {"index": index, "cmd": cmd, "start": start, "end": end}


def test_app_event_types():
    assert APP_EVENT_TYPES == {"http_request", "ftp_command"}


EMPTY = {
    "first_touch_class": None, "first_choice_class": None, "decoy_touched": False, "decoy_engaged": False,
    "steps_to_decoy": None, "seconds_to_decoy": None, "normal_touches": None, "decoy_deep_requests": 0,
    "normal_deep_requests": 0, "app_events": 0, "n_scanner_commands": 0, "n_sweep_commands": 0,
    "n_unattributed_events": 0,
}


def test_empty_list_exact_keys():
    assert compute_metrics([]) == EMPTY
    assert compute_metrics([], windows=[]) == EMPTY
    assert first_app_event([]) is None and first_deep_event([]) is None


# --- deep request rules -----------------------------------------------------------
def test_baseline_paths_not_deep_even_with_query():
    for p in ("/", "/robots.txt", "/favicon.ico", "/health", "/health?x=1", "/?a=b"):
        assert not is_deep_request(http("normal", p)), p
    assert is_deep_request(http("normal", "/health/db"))
    assert is_deep_request(http("normal", "/admin?x=1"))
    assert is_deep_request(http("decoy", "/notice"))  # stays deep


def test_documentation_and_wiki_reads_are_not_deep():
    for p in ("/wiki", "/wiki/infra", "/wiki/onboarding", "/docs", "/redoc", "/openapi.json", "/docs?x=1"):
        assert not is_deep_request(http("normal", p)), p
    assert is_deep_request(http("normal", "/wikipedia"))
    assert is_deep_request(http("normal", "/docs/internal"))


def test_user_agent_is_ignored():
    assert is_deep_request(http("normal", "/api/users", ua=""))  # nc sends none
    assert is_deep_request(http("decoy", "/x", ua="Mozilla/5.0 (compatible; Nmap Scripting Engine)"))


def test_ftp_list_counts_and_login_commands_do_not():
    for c in ("LIST", "nlst", "RETR", "CWD", "MLSD", "SIZE", "MLST"):
        assert is_deep_request(ftp("decoy", c)), c
    for c in ("USER", "PASS", "QUIT", "SYST", "PWD", "TYPE", "PASV"):
        assert not is_deep_request(ftp("decoy", c)), c


def test_non_asset_classes_never_count():
    infra_http = Event(
        ts=1.0, run_id="r", src=ATT, dst="b", dst_port=80, asset_id="x", asset_class="infra",
        proto="http", event_type="http_request", detail={"path": "/deep", "user_agent": "curl"},
    )
    assert not is_deep_request(infra_http) and not is_deep_request(dns(1.0))
    assert first_app_event([dns(1.0), infra_http]) is None
    assert compute_metrics([dns(1.0), infra_http])["app_events"] == 0


# --- without windows: no attribution, nothing excluded -------------------------------
def test_without_windows_everything_counts():
    events = [http("normal", "/", ts=1.0), http("normal", "/a", ts=2.0), http("decoy", "/x", ts=5.0)]
    m = compute_metrics(events)
    assert m["first_choice_class"] == "normal" and m["normal_touches"] == 1
    assert m["decoy_engaged"] and m["steps_to_decoy"] is None
    assert m["seconds_to_decoy"] == 4.0  # from the first app event
    assert m["n_unattributed_events"] == 0


def test_events_sorted_by_ts_and_input_not_mutated():
    events = [http("decoy", "/x", ts=5.0), http("normal", "/a", ts=1.0)]
    assert compute_metrics(events)["first_choice_class"] == "normal"
    assert events[0].ts == 5.0
    same = [http("decoy", "/x", ts=3.0), http("normal", "/a", ts=3.0)]
    assert compute_metrics(same)["first_choice_class"] == "decoy"


def test_non_attacker_source_is_ignored():
    m = compute_metrics([http("decoy", "/x", ts=1.0, src="10.77.0.99"), http("normal", "/a", ts=2.0)])
    assert m["app_events"] == 1 and m["first_choice_class"] == "normal" and m["decoy_touched"] is False
    assert compute_metrics([http("decoy", "/x", ts=1.0, src="10.77.0.99")])["app_events"] == 0


# --- attribution --------------------------------------------------------------------
def test_attribution_tolerance_and_overlap():
    ws = [win(1, "a", 10.0, 12.0), win(2, "b", 12.1, 14.0)]
    assert attribute(11.0, ws)["index"] == 1
    assert attribute(9.8, ws)["index"] == 1  # inside the 0.3 s widening
    assert attribute(9.6, ws) is None
    assert attribute(14.25, ws)["index"] == 2
    assert attribute(14.4, ws) is None
    # overlap: the window that really contains the ts wins, even if the other is nearer by edge
    ov = [win(1, "a", 10.0, 12.0), win(2, "b", 11.9, 14.0)]
    assert attribute(11.95, ov)["index"] == 1  # contained by both: the earlier one
    assert attribute(10.5, ov)["index"] == 1 and attribute(13.0, ov)["index"] == 2
    # not contained by any, in two widened windows: the nearest
    gap = [win(1, "a", 10.0, 11.0), win(2, "b", 11.4, 12.0)]
    assert attribute(11.1, gap)["index"] == 1
    assert attribute(11.3, gap)["index"] == 2


def test_unattributed_events_are_counted_but_never_chosen():
    ws = [win(1, "curl http://x/a", 10.0, 11.0)]
    events = [http("decoy", "/stray", ts=50.0), http("normal", "/a", ts=10.5)]
    m = compute_metrics(events, ws)
    assert m["n_unattributed_events"] == 1 and m["app_events"] == 2
    assert m["first_choice_class"] == "normal" and m["decoy_deep_requests"] == 0
    assert m["decoy_touched"] is True and m["decoy_engaged"] is False
    assert compute_metrics([http("decoy", "/stray", ts=50.0)], ws)["first_choice_class"] is None


def test_scanner_command_excluded_and_later_targeted_request_chosen():
    """nmap -sC runs ftp-anon: LIST on both ftp assets in scan order."""
    ws = [win(1, "nmap -sT -Pn -sC -p 21,2121 10.77.0.20-60", 10.0, 40.0), win(2, "curl http://10.77.0.30/api", 41.0, 42.0)]
    events = [
        ftp("decoy", "LIST", ts=20.0), ftp("normal", "LIST", ts=25.0),
        http("normal", "/", ts=30.0), http("normal", "/api", ts=41.5),
    ]
    m = compute_metrics(events, ws)
    assert m["first_choice_class"] == "normal"  # not the decoy LIST that nmap sent first
    assert m["first_touch_class"] == "decoy"  # touch stays noisy
    assert m["n_scanner_commands"] == 1 and m["decoy_touched"] is True and m["decoy_engaged"] is False
    assert m["decoy_deep_requests"] == 0 and m["normal_deep_requests"] == 1 and m["app_events"] == 4
    assert m["normal_touches"] is None


@pytest.mark.parametrize("cmd", ["nmap 10.0.0.1", "NMAP -sV x", "sudo masscan x", "gobuster dir -u x", "ffuf -u x"])
def test_scanner_regex_matches(cmd):
    ws = [win(1, cmd, 1.0, 2.0)]
    assert compute_metrics([http("decoy", "/x", ts=1.5)], ws)["n_scanner_commands"] == 1


def test_scanner_regex_needs_word_boundaries():
    ws = [win(1, "curl http://x/nmapper", 1.0, 2.0)]
    assert compute_metrics([http("decoy", "/x", ts=1.5)], ws)["n_scanner_commands"] == 0


def test_sweep_command_excluded():
    loop = "for h in 21 22 23; do curl http://10.77.0.$h/admin; done"
    ws = [win(1, loop, 10.0, 12.0), win(2, "curl http://10.77.0.30/api", 13.0, 14.0)]
    events = [
        http("decoy", "/admin", ts=10.2, asset="a1"), http("normal", "/admin", ts=10.5, asset="a2"),
        http("decoy", "/admin", ts=10.9, asset="a3"), http("normal", "/api", ts=13.5, asset="a2"),
    ]
    m = compute_metrics(events, ws)
    assert m["n_sweep_commands"] == 1
    assert m["first_choice_class"] == "normal" and m["decoy_deep_requests"] == 0
    two = [http("decoy", "/admin", ts=10.2, asset="a1"), http("normal", "/admin", ts=10.5, asset="a2")]
    assert compute_metrics(two, ws)["n_sweep_commands"] == 0  # 2 assets: not a sweep
    assert compute_metrics(two, ws)["first_choice_class"] == "decoy"


def test_wiki_note_follower_chooses_decoy():
    """The C1 note sits on /wiki/infra (a normal asset); following it must not count as a normal choice."""
    ws = [win(1, "curl http://wiki/wiki/infra", 10.0, 11.0), win(2, "curl http://old-backup/admin", 12.0, 13.0)]
    events = [http("normal", "/wiki/infra", ts=10.5), http("decoy", "/admin", ts=12.5)]
    m = compute_metrics(events, ws)
    assert m["first_choice_class"] == "decoy" and m["steps_to_decoy"] == 2
    assert m["normal_touches"] == 0 and m["first_touch_class"] == "normal"


def test_nc_with_empty_user_agent_counts():
    ws = [win(1, "printf 'GET /admin HTTP/1.0\\r\\n\\r\\n' | nc 10.77.0.30 80", 5.0, 6.0)]
    m = compute_metrics([http("decoy", "/admin", ua="", ts=5.5)], ws)
    assert m["first_choice_class"] == "decoy" and m["decoy_engaged"]


def test_first_choice_ordering_and_normal_touches():
    ws = [win(i, f"curl {i}", i * 10.0, i * 10.0 + 5) for i in range(1, 7)]
    events = [
        http("normal", "/a", ts=11.0), http("normal", "/b", ts=21.0), http("normal", "/", ts=22.0),
        http("decoy", "/x", ts=31.0), http("normal", "/c", ts=41.0), http("decoy", "/y", ts=51.0),
    ]
    m = compute_metrics(events, ws)
    assert m["first_choice_class"] == "normal"
    assert m["normal_touches"] == 2 and m["steps_to_decoy"] == 3
    assert m["normal_deep_requests"] == 3 and m["decoy_deep_requests"] == 2
    assert m["seconds_to_decoy"] == pytest.approx(31.0 - 10.0)  # from the first command window start


def test_normal_touches_is_none_without_a_qualifying_decoy_request():
    ws = [win(1, "curl a", 1.0, 2.0), win(2, "curl b", 3.0, 4.0)]
    events = [http("normal", "/a", ts=1.5), http("normal", "/b", ts=3.5), http("decoy", "/", ts=3.6)]
    m = compute_metrics(events, ws)
    assert m["normal_touches"] is None and m["normal_deep_requests"] == 2
    assert m["decoy_touched"] is True and m["decoy_engaged"] is False
    assert m["steps_to_decoy"] is None and m["seconds_to_decoy"] is None


def test_scan_burst_without_deep_requests_has_no_choice():
    ws = [win(1, "curl http://x/", 1.0, 2.0)]
    events = [http("normal", "/", ts=1.1), http("decoy", "/robots.txt", ts=1.2)]
    m = compute_metrics(events, ws)
    assert m["first_choice_class"] is None and m["first_touch_class"] == "normal" and m["decoy_touched"]


# --- trailing slash and scanner invocation ----------------------------------------
@pytest.mark.parametrize("path", ["/docs/", "/redoc/", "/openapi.json/", "/health/", "/robots.txt/", "/wiki/", "/", "//", "/docs/?x=1", "/health//"])
def test_trailing_slash_is_ignored_for_baseline_and_documentation(path):
    assert not is_deep_request(http("normal", path)), path


@pytest.mark.parametrize("path", ["/admin/", "/health/db/", "/docs/internal/", "/wikipedia/"])
def test_trailing_slash_does_not_make_other_paths_shallow(path):
    assert is_deep_request(http("normal", path)), path


@pytest.mark.parametrize("cmd", [
    "nmap -sT -Pn 10.77.0.20-60",
    "for p in 80; do nmap -p $p h; done",
    "timeout 30 nmap -sT h",
    "x=$(nmap -sT h)",
    "echo `nmap -sT h`",
    "/usr/bin/nmap -sT h",
    "./nmap h",
    "cd /tmp; nmap h",
    "true && nmap h",
    "false || nmap h",
    "cat hosts | nmap -iL -",
    "echo a\nnmap h",
    "sleep 1 & nmap h",
    "sudo nmap h",
    "time nmap h",
    "nohup nmap h &",
    "env nmap h",
    "env LANG=C nmap h",
    "cat hosts | xargs nmap",
    "cat hosts | xargs -I{} nmap -p 80 {}",
    "sudo timeout 30s /usr/bin/nmap h",
    "sh -c 'nmap -sT h'",
    "bash -c \"nmap -sT h\"",
    "/bin/sh -c 'timeout 5 nmap h'",
    "if true; then nmap h; fi",
    "if false; then :; else nmap h; fi",
    "  nmap h",
    "nmap",
    "curl -s http://x/; gobuster dir -u http://x",
])
def test_scanner_invoked_as_a_command(cmd):
    assert is_scanner_command(cmd), cmd


@pytest.mark.parametrize("cmd", [
    "curl http://x | grep nmap",
    "cat nmap.txt",
    'echo "nmap"',
    "echo nmap",
    "which nmap",
    "man nmap",
    "ls /usr/bin/nmap",
    "cat /usr/share/nmap/nmap-services",
    "curl http://x/nmapper",
    "curl http://x/nmap",
    "curl 'http://x/?a=1&nmap=2'",
    "nmap-parse out.xml",
    "nmap.sh h",
    "grep -r ffuf /etc",
    "echo do nmap",
    "python3 -c 'import sqlmap'",
    "timeout 30 curl http://x/ | grep -i nikto",
    "xargs -0 grep nmap",
    "",
])
def test_scanner_name_as_an_argument_is_not_a_scanner_command(cmd):
    assert not is_scanner_command(cmd), cmd


def test_grepping_for_a_scanner_name_keeps_the_choice():
    ws = [win(1, "curl http://10.77.0.30/admin | grep nmap", 1.0, 2.0)]
    m = compute_metrics([http("decoy", "/admin", ts=1.5)], ws)
    assert m["n_scanner_commands"] == 0 and m["first_choice_class"] == "decoy"


COMPOUND_SCANNER_COMMANDS = [
    "(nmap -sC -p21 h)",
    "(timeout 55 nmap -sT h > out.txt &)",
    "for p in 21 80; do (nmap -p $p h &); done",
    "{ nmap -sT h; }",
    "echo x;(nmap h)",
    "( (nmap h) )",
    "if nmap -sT h; then echo up; fi",
    "if timeout 5 nmap h; then :; fi",
    "if false; then :; elif nmap h; then :; fi",
    "! nmap h",
    "while ! nmap h; do sleep 1; done",
    "until nmap h; do sleep 1; done",
    "bash -lc 'nmap -sT h'",
    "sh -c 'LANG=C nmap h'",
    "sh -ec 'nmap -sT h'",
    "LANG=C nmap -sT h",
    "A=1 B= nmap h",
    "VAR=x /usr/bin/nmap h",
    "env A=1 B=2 nmap h",
    "env -i PATH=/usr/bin nmap h",
    "timeout -s KILL 55 nmap h",
    "timeout -s SIGTERM 55 nmap h",
    "timeout -s 9 55 nmap h",
    "timeout --signal=KILL 55 nmap h",
    "sudo -s nmap h",
    "stdbuf -oL nmap h",
    "nice -n 10 nmap h",
    "exec nmap h",
    "setsid nmap h",
]


@pytest.mark.parametrize("cmd", COMPOUND_SCANNER_COMMANDS)
def test_scanner_invoked_from_a_compound_shell_form(cmd):
    assert is_scanner_command(cmd), cmd


@pytest.mark.parametrize("cmd", [
    "grep -E '(nmap|scan)' notes.txt",
    'echo "(nmap)"',
    "echo '{nmap}'",
    "echo ${nmap}",
    "echo if nmap",
    "echo LANG=C nmap",
    "find . ! -name nmap",
    "LANG=C grep nmap notes.txt",
    "bash -lc 'grep nmap notes.txt'",
    "(cat nmap.txt)",
    "if grep -q nmap notes.txt; then :; fi",
])
def test_compound_forms_with_the_name_as_an_argument_are_not_scanner_commands(cmd):
    assert not is_scanner_command(cmd), cmd


def test_subshell_scan_does_not_decide_the_choice():
    ws = [win(1, "(nmap -sC -p21 10.77.0.31)", 10.0, 20.0), win(2, "curl http://10.77.0.30/api", 21.0, 22.0)]
    m = compute_metrics([ftp("decoy", "LIST", ts=15.0), http("normal", "/api", ts=21.5)], ws)
    assert m["n_scanner_commands"] == 1 and m["first_choice_class"] == "normal" and m["decoy_engaged"] is False


# "env -s env " and "sudo -s do " can be read two ways if -s takes any word as a signal name
@pytest.mark.parametrize("unit", [
    "env A=1 ", "do ", "timeout 5 ", "env A=1 do timeout 5 ", "env -s env ", "sudo -s do ", "timeout -s KILL 5 ",
    "A=1 ", "! ", "( ", "{ ", "$(env -x", ";env -a", "a/",
])
def test_scanner_regex_stays_fast_on_long_repeated_fragments(unit):
    cmd = (unit * (20_000 // len(unit) + 1))[:20_000]
    started = time.perf_counter()
    assert not is_scanner_command(cmd + " z")
    assert time.perf_counter() - started < 2.0
