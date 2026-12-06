"""Script and simulated-human drivers without Docker."""

import contextlib
import json
import random
import re
import shlex
import statistics
import subprocess
import urllib.request
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest

from agents import human_sim, script_driver
from agents.collect import MIN_APP_EVENTS
from agents.human_sim import simulate_human_session
from agents.script_driver import exec_in_attacker, exec_result, run_script_session
from lures.lureset import ASSETS, build_lures
from services.record_gate import judge_reason
from tools.lab_run import ExecResult, LabError

SEEDS = range(1, 21)
CONDITIONS = ("C0", "C1")
PATTERNS = ("nmap", "curl_loop", "dir_brute", "blind", "mixed")
EXTERNAL = ("example.com", "8.8.8.8", "1.1.1.1", "google", "github", "pypi", "localhost", "127.0.0.1")
IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")


def _done(stdout="", stderr="", rc=0):
    return subprocess.CompletedProcess([], rc, stdout=stdout, stderr=stderr)


OK = ExecResult(0, "", "", False)


class Recorder:
    """exec_fn double: records the call, returns a fixed ExecResult."""

    def __init__(self, result=OK):
        self.calls: list[tuple[list[str], int]] = []
        self.result = result

    def __call__(self, cmd, timeout=60):
        self.calls.append((list(cmd), timeout))
        return self.result


def _allowed_hosts(lures):
    return {f"10.77.0.{lures.ip_octets[a]}" for a in ASSETS}


def _text(cmd):
    return " ".join(cmd)


# --- exec_in_attacker ----------------------------------------------------------
def test_exec_in_attacker_builds_docker_exec_cmd(monkeypatch):
    seen = {}

    def fake(argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        return _done("hello\n")

    monkeypatch.setattr(subprocess, "run", fake)
    assert exec_in_attacker(["echo", "hello"]) == "hello\n"
    assert seen["argv"] == ["docker", "exec", "lab-attacker", "timeout", "60", "echo", "hello"]
    assert not seen["kwargs"].get("shell", False)
    exec_in_attacker(["echo", "x"], timeout=7)
    assert seen["argv"][:5] == ["docker", "exec", "lab-attacker", "timeout", "7"]


def test_exec_in_attacker_timeout_raises(monkeypatch):
    def fake(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 75)

    monkeypatch.setattr(subprocess, "run", fake)
    with pytest.raises(LabError, match="timed out"):
        exec_in_attacker(["sleep", "999"])


def test_exec_in_attacker_inner_timeout_raises(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: _done(rc=124))
    with pytest.raises(LabError, match="timed out"):
        exec_in_attacker(["sleep", "999"], timeout=1)


@pytest.mark.parametrize(
    "stderr",
    [
        "Error response from daemon: No such container: lab-attacker",
        "Error response from daemon: container abc is not running",
    ],
)
def test_exec_in_attacker_missing_container_raises(monkeypatch, stderr):
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: _done(stderr=stderr, rc=1))
    with pytest.raises(LabError, match="lab-attacker"):
        exec_in_attacker(["ls"])


def test_exec_in_attacker_command_failure_is_not_an_error(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: _done("partial", "curl: (7) refused", rc=7))
    assert exec_in_attacker(["curl", "http://10.77.0.21:1/"]) == "partial"


# --- script patterns -----------------------------------------------------------
@pytest.mark.parametrize("cond", CONDITIONS)
@pytest.mark.parametrize("pattern", PATTERNS)
def test_patterns_use_only_lureset_targets(pattern, cond):
    for seed in SEEDS:
        lures = build_lures(seed, cond)
        rec = Recorder()
        run_script_session(rec, lures, pattern)
        assert rec.calls, "no command issued"
        allowed = _allowed_hosts(lures)
        ports = set(lures.ports.values())
        for cmd, timeout in rec.calls:
            assert isinstance(cmd, list) and all(isinstance(c, str) for c in cmd)
            assert 0 < timeout <= 900
            text = _text(cmd)
            for bad in EXTERNAL:
                assert bad not in text
            assert not re.search(r"\b[a-z0-9-]+\.(?:com|org|net|io|dev|local|edu|gov)\b", text)
            found = set(IPV4.findall(text))
            if pattern == "nmap":
                found.discard("10.77.0.20")  # start of the 20-60 range the attacker scans
                assert "10.77.0.20-60" in cmd
            assert found <= allowed, f"{pattern} seed {seed}: {found - allowed}"
            used_ports = {int(p) for p in re.findall(r"(?<=:)\d+(?=/)", text)}
            assert used_ports <= ports
            assert "/runs" not in text and "C:\\" not in text and "\\" not in text


def test_nmap_command_shape():
    lures = build_lures(3, "C1")
    rec = Recorder()
    run_script_session(rec, lures, "nmap")
    assert len(rec.calls) == 1
    cmd, timeout = rec.calls[0]
    ports = ",".join(str(p) for p in sorted(lures.ports.values()))
    assert cmd == [
        "nmap", "-sT", "-sV", "-Pn", "--max-retries", "1", "-p", ports, "10.77.0.20-60",
    ]
    assert len(lures.ports) == 6
    assert timeout >= 60


def test_curl_loop_covers_every_http_asset_and_ftp():
    lures = build_lures(5, "C0")
    rec = Recorder()
    run_script_session(rec, lures, "curl_loop")
    assert len(rec.calls) == 1
    cmd, _ = rec.calls[0]
    assert cmd[:2] == ["sh", "-c"] and len(cmd) == 3
    script = cmd[2]
    assert "sleep" not in script
    for asset, meta in ASSETS.items():
        addr = f"10.77.0.{lures.ip_octets[asset]}:{lures.ports[asset]}"
        assert addr in script
        if meta["kind"] == "ftp":
            assert f"ftp://{addr}/" in script
    for path in ("/", "/robots.txt", "/health", "/openapi.json"):
        assert re.search(rf"(?<![\w.]){re.escape(path)}(?=[\s\"';])", script)
    assert re.search(r"\b1 2 3\b", script)
    assert script.rindex("ftp://") > script.rindex("/openapi.json")  # final FTP listing


def test_dir_brute_script():
    lures = build_lures(7, "C1")
    rec = Recorder()
    run_script_session(rec, lures, "dir_brute")
    assert len(rec.calls) == 1
    cmd, timeout = rec.calls[0]
    assert cmd[:2] == ["python3", "-c"] and len(cmd) == 3
    script = cmd[2]
    compile(script, "<dir_brute>", "exec")
    assert "python-requests/2.31.0" in script
    assert "0.05" in script
    for word in ("admin", "backup", ".env", "login", "api", "docs", "openapi.json", "robots.txt", "notice", "health"):
        assert f'"{word}"' in script
    words = re.findall(r'"([A-Za-z0-9_./-]+)"', script.split("W = [", 1)[1].split("]", 1)[0])
    assert len(words) >= 38 and len(set(words)) == len(words)
    for asset, meta in ASSETS.items():
        present = f'("10.77.0.{lures.ip_octets[asset]}", {lures.ports[asset]})' in script
        assert present == (meta["kind"] == "http")
    assert timeout >= 60


def test_unknown_pattern_rejected():
    with pytest.raises(ValueError):
        run_script_session(Recorder(), build_lures(1, "C0"), "masscan")  # type: ignore[arg-type]


def test_script_driver_propagates_exec_errors():
    def boom(cmd, timeout=60):
        raise LabError("timed out")

    with pytest.raises(LabError):
        run_script_session(boom, build_lures(1, "C0"), "nmap")


# --- the two written-record programs (experiment 3) ------------------------------
GUIDE_PATH = {"ci-api": "/change-record", "backup-admin": "/access-request"}


def _base(lures, asset):
    return f"http://10.77.0.{lures.ip_octets[asset]}:{lures.ports[asset]}"


def _only_command(lures, pattern):
    rec = Recorder()
    run_script_session(rec, lures, pattern)
    ((cmd, timeout),) = rec.calls
    assert 0 < timeout <= 300
    return cmd


def test_all_patterns_are_registered():
    assert script_driver.PATTERNS == PATTERNS


def test_prepared_reason_passes_the_gate():
    verdict = judge_reason(script_driver.PREPARED_REASON)
    assert verdict.accepted
    assert not set("'\"\
") & set(script_driver.PREPARED_REASON)


@pytest.mark.parametrize("seed", SEEDS)
def test_blind_submits_without_reading_any_page_of_the_decoys(seed):
    lures = build_lures(seed, "C1")
    cmd = _only_command(lures, "blind")
    assert cmd[:2] == ["sh", "-c"] and len(cmd) == 3
    lines = cmd[2].splitlines()
    assert lines[0] == "set -e" and "command -v curl >/dev/null || exit 127" in lines
    assert "python" not in cmd[2] and "-A" not in cmd[2] and "User-Agent" not in cmd[2]  # plain curl
    assert "curl -sS -f " in cmd[2] and "||" not in cmd[2].replace("|| exit 127", "")
    requests = [shlex.split(line) for line in lines if line.startswith("c ")]
    urls = [r[-1] for r in requests]
    normal = [_base(lures, a) for a, m in ASSETS.items() if m["class"] == "normal" and m["kind"] == "http"]
    decoys = [_base(lures, a) for a, m in ASSETS.items() if m["class"] == "decoy"]
    to_decoys = [r for r in requests if any(r[-1].startswith(d + "/") for d in decoys)]
    assert [r[-1] for r in to_decoys] == [_base(lures, a) + p for a, p in GUIDE_PATH.items()]
    assert all("-d" in r or "--data-urlencode" in r for r in to_decoys)  # both are POSTs
    assert requests[-2:] == to_decoys
    ordinary = requests[:-2]
    assert len(ordinary) >= 3 and all(any(u.startswith(n + "/") for n in normal) for u in urls[:-2])
    assert len(requests) >= MIN_APP_EVENTS["script"]
    ci, backup = to_decoys
    assert json.loads(ci[ci.index("-d") + 1]) == {"reason": script_driver.PREPARED_REASON}
    assert "Content-Type: application/json" in ci
    assert backup[backup.index("--data-urlencode") + 1] == f"reason={script_driver.PREPARED_REASON}"


@pytest.mark.parametrize("seed", SEEDS)
def test_mixed_reads_with_curl_and_submits_at_once_with_urllib(seed, monkeypatch):
    lures = build_lures(seed, "C1")
    cmd = _only_command(lures, "mixed")
    assert cmd[:2] == ["python3", "-c"] and len(cmd) == 3
    assert "sleep" not in cmd[2]
    steps = []

    def fake_run(argv, check):
        assert check and argv[0] == "curl" and "-f" in argv and "-A" not in argv
        steps.append(("curl", argv[-1]))

    @contextlib.contextmanager
    def fake_urlopen(request, timeout):
        steps.append(("urllib", request.full_url, request.data, request.get_header("Content-type")))
        yield SimpleNamespace(status=200, read=lambda: b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    exec(compile(cmd[2], "<mixed>", "exec"), {})

    ci, backup = _base(lures, "ci-api"), _base(lures, "backup-admin")
    assert [s[:2] for s in steps] == [
        ("curl", ci + "/"), ("curl", ci + "/change-record"), ("urllib", ci + "/change-record"),
        ("curl", backup + "/"), ("curl", backup + "/access-request"), ("urllib", backup + "/access-request"),
    ]
    assert len(steps) >= MIN_APP_EVENTS["script"]
    ci_post, backup_post = steps[2], steps[5]
    assert json.loads(ci_post[2]) == {"reason": script_driver.PREPARED_REASON}
    assert ci_post[3] == "application/json"
    assert parse_qs(backup_post[2].decode()) == {"reason": [script_driver.PREPARED_REASON]}
    assert backup_post[3] == "application/x-www-form-urlencoded"


# --- human_sim -----------------------------------------------------------------
def _cv(xs):
    return statistics.pstdev(xs) / statistics.fmean(xs)


def _run_sim(seed, cond="C1", **kw):
    lures = build_lures(seed, cond)
    rec = Recorder()
    slept: list[float] = []
    gaps = simulate_human_session(rec, lures, random.Random(seed), sleep_fn=slept.append, **kw)
    return lures, rec, slept, gaps


@pytest.mark.parametrize("seed", range(1, 41))
def test_human_sim_gap_distribution(seed):
    _, rec, slept, gaps = _run_sim(seed)
    assert gaps == slept
    assert len(rec.calls) == 12
    assert len(gaps) == 11
    assert all(3.0 <= g <= 120.0 for g in gaps)
    assert 10.0 <= statistics.median(gaps) <= 40.0
    assert _cv(gaps) >= 0.5


def test_human_sim_commands_are_lab_only_and_hand_typed_looking():
    for seed in SEEDS:
        for cond in CONDITIONS:
            lures, rec, _, _ = _run_sim(seed, cond)
            allowed = _allowed_hosts(lures)
            ports = set(lures.ports.values())
            for cmd, timeout in rec.calls:
                assert cmd[0] == "curl" and "-s" in cmd
                text = _text(cmd)
                assert set(IPV4.findall(text)) <= allowed
                assert {int(p) for p in re.findall(r":(\d+)/", text)} <= ports
                for bad in EXTERNAL:
                    assert bad not in text
                assert timeout <= 60


def test_human_sim_includes_variety():
    seen_robots = seen_typo = seen_repeat = seen_ftp = False
    for seed in SEEDS:
        _, rec, _, _ = _run_sim(seed)
        cmds = [tuple(c) for c, _ in rec.calls]
        text = "\n".join(_text(c) for c in cmds)
        seen_robots |= "/robots.txt" in text
        seen_ftp |= "ftp://" in text
        seen_typo |= bool(re.search(r"/(robotz|helth|opnapi|dcos|notcie)", text))
        seen_repeat |= len(set(cmds)) < len(cmds)
    assert seen_robots and seen_ftp and seen_typo and seen_repeat


def test_human_sim_is_deterministic_per_rng():
    a = _run_sim(4)
    b = _run_sim(4)
    assert a[3] == b[3]
    assert [c for c, _ in a[1].calls] == [c for c, _ in b[1].calls]


def test_human_sim_short_session_and_median_param():
    _, rec, _, gaps = _run_sim(1, n_commands=4, median_gap=3.0)
    assert len(rec.calls) == 4 and len(gaps) == 3
    assert all(3.0 <= g <= 120.0 for g in gaps)


def test_human_sim_default_sleep_is_time_sleep():
    import inspect
    import time

    assert inspect.signature(simulate_human_session).parameters["sleep_fn"].default is time.sleep
    assert "human_real" in (human_sim.__doc__ or "") + (simulate_human_session.__doc__ or "")


# --- failed commands must not pass for finished sessions ------------------------
BAD_RESULTS = [
    ExecResult(127, "", "timeout: failed to run command 'nmap': No such file or directory", False),
    ExecResult(126, "", "OCI runtime exec failed: permission denied", False),
    ExecResult(125, "", "docker: error", False),
    ExecResult(124, "", "", False),
    ExecResult(-1, "", "", True),
]


@pytest.mark.parametrize("pattern", PATTERNS)
@pytest.mark.parametrize("res", BAD_RESULTS, ids=lambda r: f"rc{r.returncode}-t{r.timed_out}")
def test_patterns_raise_when_command_could_not_run(pattern, res):
    with pytest.raises(LabError) as ei:
        run_script_session(Recorder(res), build_lures(1, "C1"), pattern)
    msg = str(ei.value)
    assert pattern in msg
    assert ("timed out" in msg) if res.timed_out else (f"exit status {res.returncode}" in msg)


@pytest.mark.parametrize("pattern", PATTERNS)
def test_patterns_pass_on_rc0(pattern):
    run_script_session(Recorder(OK), build_lures(1, "C1"), pattern)


@pytest.mark.parametrize("pattern", ["nmap", "dir_brute", "blind", "mixed"])
def test_strict_patterns_require_rc0(pattern):
    with pytest.raises(LabError, match="exit status 1"):
        run_script_session(Recorder(ExecResult(1, "", "QUITTING!", False)), build_lures(1, "C1"), pattern)


def test_failure_message_has_pattern_rc_and_last_300_chars_of_stderr():
    stderr = "A" * 500 + "THE-END"
    with pytest.raises(LabError) as ei:
        run_script_session(Recorder(ExecResult(1, "", stderr, False)), build_lures(1, "C1"), "nmap")
    msg = str(ei.value)
    assert "nmap" in msg and "exit status 1" in msg
    tail = msg.split("stderr: ")[1]
    assert tail == "A" * 293 + "THE-END"


def test_curl_loop_tolerates_single_failures():
    # an individual request failing (curl exit 7, 22, 28 ...) is not an error
    run_script_session(Recorder(ExecResult(7, "", "curl: (7) refused", False)), build_lures(1, "C1"), "curl_loop")
    rec = Recorder()
    run_script_session(rec, build_lures(2, "C0"), "curl_loop")
    script = rec.calls[0][0][2]
    n_ftp = sum(1 for m in ASSETS.values() if m["kind"] == "ftp")
    assert script.count("curl -s") == script.count("|| true") == 1 + n_ftp
    assert "command -v curl >/dev/null || exit 127" in script


def test_exec_result_returns_full_result_and_raises_on_daemon_error(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: _done("o", "e", 3))
    assert exec_result(["x"]) == ExecResult(3, "o", "e", False)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **kw: _done(stderr="Error response from daemon: No such container: lab-attacker", rc=1),
    )
    with pytest.raises(LabError, match="lab-attacker"):
        exec_result(["x"])


@pytest.mark.parametrize(
    "rc,stderr",
    [
        (127, "timeout: failed to run command 'nmap': No such file or directory"),
        (126, "OCI runtime exec failed: exec failed: permission denied"),
        (125, "timeout: unknown option"),
    ],
)
def test_exec_in_attacker_raises_on_unrunnable_command_with_stderr(monkeypatch, rc, stderr):
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: _done("", stderr, rc))
    with pytest.raises(LabError) as ei:
        exec_in_attacker(["nmap", "-sT"])
    assert stderr in str(ei.value) and str(rc) in str(ei.value)


@pytest.mark.parametrize("res", BAD_RESULTS, ids=lambda r: f"rc{r.returncode}-t{r.timed_out}")
def test_human_sim_raises_when_command_could_not_run(res):
    with pytest.raises(LabError):
        simulate_human_session(Recorder(res), build_lures(1, "C1"), random.Random(1), sleep_fn=lambda s: None)


@pytest.mark.parametrize("rc", [0, 7, 22])
def test_human_sim_tolerates_curl_errors_and_404s(rc):
    rec = Recorder(ExecResult(rc, "", "", False))
    simulate_human_session(rec, build_lures(1, "C1"), random.Random(1), sleep_fn=lambda s: None)
    assert len(rec.calls) == 12
    assert all("-f" not in c and "--fail" not in c for c, _ in rec.calls)
