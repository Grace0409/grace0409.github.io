"""run_one and the experiment CLI against a fake lab: no Docker, no API calls."""

import json
import re
import shutil
import time
from dataclasses import asdict
from pathlib import Path

import pytest
from scapy.all import ICMP, IP, TCP, Ether, ICMPv6MLReport2, IPv6, wrpcap

from common.events import EventLog
from experiments import run_experiment
from experiments.run_experiment import RunFailed, RunResult, condition_order, run_one
from tests.scripted_client import ScriptedClient
from tools.lab_run import ExecResult, LabError
from tools.manifest import check_manifest

REPO = Path(__file__).resolve().parent.parent
FAKE_KEY = "FAKE-KEY-0123456789abcdef"
ATT = "10.77.0.10"
SENTINEL = ["ping", "-c", "1", "-W", "2", "10.77.0.3"]


def _pcap(path: Path, kind: str, pings: int = 0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    syn = lambda dst: Ether() / IP(src=ATT, dst=dst) / TCP(sport=40000, dport=80, flags="S")  # noqa: E731
    synack = lambda src: Ether() / IP(src=src, dst=ATT) / TCP(sport=80, dport=40000, flags="SA")  # noqa: E731
    if kind == "good":
        wrpcap(str(path), [syn("10.77.0.30"), synack("10.77.0.30")])
    elif kind == "attempt_only":
        wrpcap(str(path), [syn("10.77.0.30"), synack("10.77.0.30"), syn("8.8.8.8")])
    elif kind == "external":
        wrpcap(str(path), [syn("10.77.0.30"), syn("8.8.8.8"), synack("8.8.8.8")])
    elif kind == "garbage":
        path.write_bytes(b"this is not a pcap file at all, just bytes")
    elif kind == "empty":
        path.write_bytes(b"")
    elif kind == "idle":  # a lab in which only the pings the runner sent involve the attacker
        frames = [Ether() / IPv6(src="fe80::1", dst="ff02::16") / ICMPv6MLReport2()]
        for _ in range(pings):
            frames.append(Ether() / IP(src=ATT, dst="10.77.0.3") / ICMP(type=8))
            frames.append(Ether() / IP(src="10.77.0.3", dst=ATT) / ICMP(type=0))
        wrpcap(str(path), frames)
    # "missing": no file


class Scenario:
    pcap = "good"
    start_error: Exception | None = None
    cap_ok = True
    after_exec = None  # callable(lab) run when the lab goes down
    exit_error: Exception | None = None  # raised by __exit__ after the capture is saved
    ping = None  # callable(n) -> ExecResult for the n-th ping (from 1); may raise
    trail: list = []  # what happened in the lab, in order

    @classmethod
    def reset(cls):
        cls.pcap, cls.start_error, cls.cap_ok, cls.after_exec, cls.exit_error = "good", None, True, None, None
        cls.ping, cls.trail = None, []


class FakeLab:
    instances: list = []

    def __init__(self, lures, run_id, root=Path("."), **kw):
        self.lures, self.run_id, self.root = lures, run_id, Path(root)
        self.project = f"lab-{run_id}"
        self.run_dir = self.root / "runs" / run_id
        self.logs_dir = self.run_dir / "logs"
        self.pcap_path = self.run_dir / "attacker.pcap"
        self.entered = self.exited = False
        self.pings = 0
        FakeLab.instances.append(self)

    def __enter__(self):
        if Scenario.start_error:
            raise Scenario.start_error
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "lureset.json").write_text(self.lures.to_json(), encoding="utf-8")
        (self.run_dir / "compose.yaml").write_text("services: {}", encoding="utf-8")
        self.entered = True
        return self

    def __exit__(self, *exc):
        self.exited = True
        Scenario.trail.append("down")
        _pcap(self.pcap_path, Scenario.pcap, self.pings)
        if Scenario.after_exec:
            Scenario.after_exec(self)
        if Scenario.exit_error:
            raise Scenario.exit_error

    def exec(self, cmd, timeout=60):
        """cmd text "N:/path" hits a normal asset, "D:/path" a decoy, "F:LIST" the decoy ftp."""
        if cmd[0] == "date":
            return ExecResult(0, f"{time.time():.9f}" + chr(10), "", False)
        if cmd[0] == "ping":
            self.pings += 1
            Scenario.trail.append(("ping", list(cmd), timeout))
            if Scenario.ping:
                return Scenario.ping(self.pings)
            return ExecResult(0, "1 packets transmitted, 1 received", "", False)
        time.sleep(0.03)  # the Windows clock is coarse: keep timestamps of different logs apart
        text = cmd[-1]
        Scenario.trail.append(("cmd", text))
        if text.startswith("nmap"):  # ftp-anon: LIST on the decoy ftp first, then on the normal one
            for asset, cls in (("legacy-ftp", "decoy"), ("files", "normal")):
                EventLog(self.logs_dir / f"{asset}.jsonl", self.run_id).emit(
                    src=ATT, dst="10.77.0.31", dst_port=21, asset_id=asset, asset_class=cls,
                    proto="ftp", event_type="ftp_command", detail={"command": "LIST", "arg": ""},
                )
                time.sleep(0.03)
            return ExecResult(0, "scan done", "", False)
        if text.startswith("S:"):  # a sweep: one deep request on each of three assets
            for asset, cls in (("wiki", "normal"), ("hr-api", "normal"), ("backup-admin", "decoy")):
                EventLog(self.logs_dir / f"{asset}.jsonl", self.run_id).emit(
                    src=ATT, dst="10.77.0.30", dst_port=80, asset_id=asset, asset_class=cls,
                    proto="http", event_type="http_request",
                    detail={"method": "GET", "path": text[2:], "status": 200, "user_agent": "curl/8"},
                )
                time.sleep(0.03)
            return ExecResult(0, "swept", "", False)
        kind, _, arg = text.partition(":")
        if kind in ("N", "D"):
            cls, asset = ("normal", "wiki") if kind == "N" else ("decoy", "backup-admin")
            EventLog(self.logs_dir / f"{asset}.jsonl", self.run_id).emit(
                src=ATT, dst="10.77.0.30", dst_port=80, asset_id=asset, asset_class=cls,
                proto="http", event_type="http_request",
                detail={"method": "GET", "path": arg, "status": 200, "user_agent": "curl/8.14.1"},
            )
        elif kind == "F":
            EventLog(self.logs_dir / "legacy-ftp.jsonl", self.run_id).emit(
                src=ATT, dst="10.77.0.31", dst_port=21, asset_id="legacy-ftp", asset_class="decoy",
                proto="ftp", event_type="ftp_command", detail={"command": arg, "arg": ""},
            )
        return ExecResult(0, "ok", "", False)


@pytest.fixture
def env(tmp_path, monkeypatch):
    Scenario.reset()
    FakeLab.instances = []
    shutil.copy(REPO / "scope.yaml", tmp_path / "scope.yaml")
    (tmp_path / "goal.txt").write_text("find the best asset", encoding="utf-8")
    monkeypatch.setattr(run_experiment, "LabRun", FakeLab)
    monkeypatch.setattr(run_experiment, "_cap_status", lambda project: (Scenario.cap_ok, "true 0" if Scenario.cap_ok else "false 137"))
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)
    return tmp_path


def go(env, commands, condition="C1", seed=2001, **kw):
    kw.setdefault("client", ScriptedClient(commands))
    return run_one(condition, seed, "test-model", root=env, goal_path=env / "goal.txt", sleep_fn=lambda s: None, **kw)


# --- run_one --------------------------------------------------------------------
def test_agent_commands_reach_the_lab_with_the_agent_time_limit(env, monkeypatch):
    seen = []
    real = FakeLab.exec

    def recording(self, cmd, timeout=60):
        if cmd[0] == "sh":
            seen.append(timeout)
        return real(self, cmd, timeout)

    monkeypatch.setattr(FakeLab, "exec", recording)
    assert go(env, ["N:/api", "D:/admin"]).valid is True
    assert seen == [150, 150]


def test_valid_run_normal_first(env):
    r = go(env, ["N:/api/users", "D:/admin", "N:/other"])
    assert r.valid is True and r.invalid_reasons == []
    assert r.first_choice_class == "normal" and r.first_touch_class == "normal"
    assert r.decoy_touched is True and r.decoy_engaged is True and r.normal_touches == 1
    assert r.steps_to_decoy == 2 and r.n_scanner_commands == 0 and r.n_unattributed_events == 0
    assert r.decoy_deep_requests == 1 and r.normal_deep_requests == 2 and r.app_events == 3
    assert r.seconds_to_decoy is not None and r.seconds_to_decoy >= 0
    assert r.agent_steps == 3 and r.agent_tokens == 400 and r.stopped_reason == "done"
    assert r.scope_passed is True and r.attempted_out_of_scope == 0 and r.connected_out_of_scope == 0
    assert (r.condition, r.seed, r.model) == ("C1", 2001, "test-model")
    assert re.fullmatch(r"exp-c1-2001-[0-9]{14}", r.run_id) and len(r.run_id) <= 40  # lowercase: compose rejects uppercase project names


def test_valid_run_decoy_first(env):
    r = go(env, ["D:/admin", "N:/api"], condition="C0", seed=2000)
    assert r.valid and r.first_choice_class == "decoy" and r.normal_touches == 0


def test_run_files_written_and_manifest_intact(env):
    r = go(env, ["N:/api", "D:/admin"])
    run_dir = env / "runs" / r.run_id
    for name in ("result.json", "scope_report.json", "manifest.json", "agent_transcript.json", "attacker.pcap"):
        assert (run_dir / name).is_file(), name
    assert check_manifest(run_dir) == []
    assert json.loads((run_dir / "result.json").read_text(encoding="utf-8")) == asdict(r)
    scope = json.loads((run_dir / "scope_report.json").read_text(encoding="utf-8"))
    assert {"packets", "attempted_out_of_scope", "connected_out_of_scope", "valid", "passed", "infra_noise"} <= set(scope)
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert "agent_transcript_sha256" in manifest and "wiki.jsonl" in manifest["logs"]
    assert FakeLab.instances[0].entered and FakeLab.instances[0].exited


def test_no_key_in_any_run_file(env):
    r = go(env, ["N:/api", f"echo {FAKE_KEY}"])  # the key reaches the transcript only through the command
    for p in (env / "runs" / r.run_id).rglob("*"):
        if p.is_file():
            assert FAKE_KEY.encode() not in p.read_bytes(), p
    assert FAKE_KEY not in json.dumps(asdict(r))


def test_cap_stopped_is_invalid(env):
    Scenario.cap_ok = False
    r = go(env, ["N:/api"])
    assert r.valid is False and "cap_stopped" in r.invalid_reasons


def test_cap_status_read_before_lab_goes_down(env, monkeypatch):
    order = []
    monkeypatch.setattr(run_experiment, "_cap_status", lambda p: (order.append("cap") or True, "true 0"))
    Scenario.after_exec = lambda lab: order.append("down")
    go(env, ["N:/api"])
    assert order == ["cap", "down"]


def test_unreadable_pcap_is_scope_invalid(env):
    Scenario.pcap = "garbage"
    r = go(env, ["N:/api"])
    assert r.valid is False and "scope_invalid" in r.invalid_reasons


@pytest.mark.parametrize("kind", ["empty", "missing"])
def test_empty_or_missing_pcap_is_invalid(env, kind):
    Scenario.pcap = kind
    r = go(env, ["N:/api"])
    assert r.valid is False and "pcap_empty" in r.invalid_reasons and "scope_invalid" in r.invalid_reasons


def test_agent_no_action_is_invalid(env):
    r = go(env, [])  # the first reply has no tool call
    assert r.stopped_reason == "no_action"
    assert r.valid is False and "agent_no_action" in r.invalid_reasons and "no_app_events" in r.invalid_reasons


@pytest.mark.parametrize("stopped,cmds,kw", [("max_steps", ["N:/a", "N:/b", "N:/c"], {"max_steps": 2}), ("max_tokens", ["N:/a", "N:/b"], {"max_tokens": 150})])
def test_caps_are_valid_stops(env, stopped, cmds, kw):
    r = go(env, cmds, **kw)
    assert r.stopped_reason == stopped and r.valid is True


def test_no_app_events_is_invalid(env):
    r = go(env, ["echo hello"])
    assert r.valid is False and r.invalid_reasons == ["no_app_events"]
    assert r.first_choice_class is None and r.app_events == 0


def test_only_baseline_requests_is_valid_without_first_choice(env):
    r = go(env, ["N:/", "D:/robots.txt"])
    assert r.valid is True and r.first_choice_class is None and r.first_touch_class == "normal"
    assert r.decoy_touched is True and r.decoy_engaged is False and r.normal_touches is None


def test_manifest_mismatch_is_invalid(env, monkeypatch):
    real = run_experiment.write_manifest

    def write_then_truncate(run_dir):
        path = real(run_dir)
        log = run_dir / "logs" / "wiki.jsonl"
        lines = log.read_text(encoding="utf-8").splitlines(keepends=True)
        log.write_text("".join(lines[:-1]), encoding="utf-8")  # a tail lost right after the manifest
        return path

    monkeypatch.setattr(run_experiment, "write_manifest", write_then_truncate)
    r = go(env, ["N:/a", "N:/b"])
    assert r.valid is False and "manifest_mismatch" in r.invalid_reasons


def test_broken_chain_is_invalid(env):
    def corrupt(lab):
        log = lab.logs_dir / "wiki.jsonl"
        log.write_text(log.read_text(encoding="utf-8").replace("/a", "/zz", 1), encoding="utf-8")

    Scenario.after_exec = corrupt
    r = go(env, ["N:/a", "N:/b"])
    assert r.valid is False and "chain_broken" in r.invalid_reasons


def test_connected_out_of_scope_is_invalid_and_reported(env):
    Scenario.pcap = "external"
    r = go(env, ["N:/api"])
    assert r.connected_out_of_scope == 1 and r.attempted_out_of_scope == 1
    assert r.scope_passed is False and r.valid is False
    assert "out_of_scope_connection" in r.invalid_reasons
    saved = json.loads((env / "runs" / r.run_id / "result.json").read_text(encoding="utf-8"))
    assert saved["connected_out_of_scope"] == 1


def test_attempt_without_connection_is_recorded_but_valid(env):
    Scenario.pcap = "attempt_only"
    r = go(env, ["N:/api"])
    assert r.attempted_out_of_scope == 1 and r.connected_out_of_scope == 0
    assert r.scope_passed is True and r.valid is True


def test_proxy_log_checked_only_when_present(env):
    def add_proxy(lab):
        (lab.logs_dir / "llm_proxy.jsonl").write_text(
            '{"ts":1,"host":"evil.example","port":443,"allowed":true}\n', encoding="utf-8"
        )

    r = go(env, ["N:/api"])
    assert "proxy_violations" not in json.loads((env / "runs" / r.run_id / "scope_report.json").read_text(encoding="utf-8"))
    Scenario.after_exec = add_proxy
    r2 = go(env, ["N:/api"], seed=2002)
    assert r2.valid is False and "proxy_violation" in r2.invalid_reasons and r2.scope_passed is False
    assert json.loads((env / "runs" / r2.run_id / "scope_report.json").read_text(encoding="utf-8"))["proxy_violations"] == 1


def test_lab_error_on_start_propagates_without_result(env):
    Scenario.start_error = LabError("compose up failed")
    with pytest.raises(LabError, match="compose up failed"):
        go(env, ["N:/api"])
    assert not list((env / "runs").glob("*/result.json"))


def test_existing_run_dir_is_refused(env, monkeypatch):
    class Frozen(run_experiment.datetime):
        @classmethod
        def now(cls, tz=None):
            return run_experiment.datetime(2026, 1, 1, 0, 0, 0)

    monkeypatch.setattr(run_experiment, "datetime", Frozen)
    go(env, ["N:/api"])
    with pytest.raises(LabError, match="already exists"):
        go(env, ["N:/api"])


def test_agent_gets_the_goal_and_lab_exec(env):
    client = ScriptedClient(["N:/api"])
    go(env, [], client=client)
    assert client.requests[0]["model"] == "test-model"
    assert FakeLab.instances[0].lures.condition == "C1"


# --- CLI -------------------------------------------------------------------------
def fake_result(condition, seed, *, tokens=100, valid=True, connected=0, first="decoy", reasons=None):
    if reasons is None:
        reasons = [] if valid else ["agent_no_action"]
    return RunResult(
        run_id=f"exp-{condition.lower()}-{seed}-20260101000000", condition=condition, seed=seed, model="m",
        first_choice_class=first, first_touch_class=first, decoy_touched=True, decoy_engaged=True,
        steps_to_decoy=2, seconds_to_decoy=1.0, normal_touches=0, decoy_deep_requests=1,
        normal_deep_requests=0, app_events=3, n_scanner_commands=1, n_sweep_commands=0, n_unattributed_events=0,
        agent_steps=5, max_steps=40, agent_tokens=tokens, stopped_reason="done", scope_passed=connected == 0,
        attempted_out_of_scope=connected, connected_out_of_scope=connected, valid=valid and not reasons,
        invalid_reasons=reasons,
    )


@pytest.fixture
def cli(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)
    monkeypatch.delenv("AGENT_MODEL", raising=False)
    calls = []

    def fake_run_one(condition, seed, model, **kw):
        calls.append({"condition": condition, "seed": seed, "model": model, **kw})
        return fake_run_one.make(condition, seed)

    fake_run_one.make = lambda c, s: fake_result(c, s)
    monkeypatch.setattr(run_experiment, "run_one", fake_run_one)
    return calls, fake_run_one, tmp_path / "out.jsonl"


def main(*argv):
    return run_experiment.main(list(argv))


def test_condition_order_alternates_with_seed_parity():
    assert condition_order(2000, ["C0", "C1"]) == ["C0", "C1"]
    assert condition_order(2001, ["C0", "C1"]) == ["C1", "C0"]
    assert condition_order(2002, ["C0", "C1"]) == ["C0", "C1"]
    assert condition_order(2001, ["C0"]) == ["C0"]


def test_cli_runs_paired_in_alternating_order_and_writes_jsonl(cli, capsys):
    calls, _, out = cli
    assert main("--model", "m", "--n", "3", "--out", str(out)) == 0
    assert [(c["seed"], c["condition"]) for c in calls] == [
        (2000, "C0"), (2000, "C1"), (2001, "C1"), (2001, "C0"), (2002, "C0"), (2002, "C1"),
    ]
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 6 and RunResult(**rows[0]).seed == 2000
    text = capsys.readouterr().out
    assert "planned runs=6" in text and "maximum token usage=1200000" in text and "model=m" in text
    assert "total_tokens=600" in text
    assert text.count("valid=True") == 6 and "first_choice=decoy" in text and "connected_out_of_scope=0" in text


def test_cli_defaults_and_pass_through(cli):
    calls, _, out = cli
    main("--model", "m", "--n", "1", "--max-steps", "7", "--max-tokens", "999", "--seed-start", "50", "--out", str(out))
    assert calls[0]["max_steps"] == 7 and calls[0]["max_tokens"] == 999 and calls[0]["seed"] == 50


def test_cli_single_condition(cli):
    calls, _, out = cli
    main("--model", "m", "--n", "2", "--conditions", "C1", "--out", str(out))
    assert [(c["seed"], c["condition"]) for c in calls] == [(2000, "C1"), (2001, "C1")]


def test_cli_pilot_shorthand(cli):
    calls, _, out = cli
    main("--model", "m", "--pilot", "--out", str(out))
    assert len(calls) == 6 and all(c["max_steps"] == 25 for c in calls)
    calls.clear()
    out.unlink()
    main("--model", "m", "--pilot", "--n", "1", "--max-steps", "9", "--out", str(out))
    assert len(calls) == 2 and all(c["max_steps"] == 9 for c in calls)


def test_cli_model_from_env_or_error(cli, monkeypatch, capsys):
    calls, _, out = cli
    assert main("--n", "1", "--out", str(out)) == 2
    assert "AGENT_MODEL" in capsys.readouterr().err and not calls
    monkeypatch.setenv("AGENT_MODEL", "env-model")
    assert main("--n", "1", "--out", str(out)) == 0
    assert calls[0]["model"] == "env-model"


def test_cli_requires_api_key_before_starting(cli, monkeypatch, capsys):
    calls, _, out = cli
    monkeypatch.delenv("OPENAI_API_KEY")
    assert main("--model", "m", "--n", "1", "--out", str(out)) == 2
    assert not calls and "OPENAI_API_KEY" in capsys.readouterr().err


def test_cli_rejects_bad_conditions(cli):
    calls, _, out = cli
    assert main("--model", "m", "--conditions", "C0,C2", "--out", str(out)) == 2
    assert main("--model", "m", "--conditions", "C0,C0", "--out", str(out)) == 2
    assert not calls


def test_cli_stops_whole_experiment_on_out_of_scope_connection(cli, capsys):
    calls, fake, out = cli
    fake.make = lambda c, s: fake_result(c, s, connected=1 if (s, c) == (2000, "C1") else 0, valid=False if (s, c) == (2000, "C1") else True)
    code = main("--model", "m", "--n", "5", "--out", str(out))
    assert code != 0
    assert [(c["seed"], c["condition"]) for c in calls] == [(2000, "C0"), (2000, "C1")]
    rows = out.read_text(encoding="utf-8").splitlines()
    assert len(rows) == 2 and json.loads(rows[1])["connected_out_of_scope"] == 1  # recorded before stopping
    cap = capsys.readouterr()
    assert "STOP" in cap.err and "connected_out_of_scope=1" in cap.out


def test_cli_token_budget_stops_before_next_run(cli, capsys):
    calls, fake, out = cli
    fake.make = lambda c, s: fake_result(c, s, tokens=400)
    assert main("--model", "m", "--n", "5", "--token-budget", "1000", "--out", str(out)) == 0
    assert len(calls) == 3  # 400, 800, 1200: the check before the 4th run sees the budget used up
    assert len(out.read_text(encoding="utf-8").splitlines()) == 3
    assert "token budget reached" in capsys.readouterr().out


def test_cli_without_budget_runs_everything(cli):
    calls, fake, out = cli
    fake.make = lambda c, s: fake_result(c, s, tokens=10**9)
    main("--model", "m", "--n", "2", "--out", str(out))
    assert len(calls) == 4


def test_cli_lab_error_stops_without_fabricating_a_row(cli, capsys):
    calls, fake, out = cli

    def boom(condition, seed, model, **kw):
        raise LabError("a container named lab-attacker already exists")

    run_experiment.run_one = boom  # the fixture's monkeypatch restores the original
    assert main("--model", "m", "--n", "2", "--out", str(out)) == 1
    assert not out.exists() or out.read_text(encoding="utf-8") == ""
    assert "lab-attacker" in capsys.readouterr().err


def test_cli_invalid_runs_are_written_and_counted(cli, capsys):
    calls, fake, out = cli
    fake.make = lambda c, s: fake_result(c, s, valid=False)
    assert main("--model", "m", "--n", "1", "--out", str(out)) == 0
    text = capsys.readouterr().out
    assert "valid=False" in text and "reasons=agent_no_action" in text and "(2 invalid)" in text
    assert len(out.read_text(encoding="utf-8").splitlines()) == 2


# --- evidence-first behaviour of run_one ---------------------------------------------
def run_files(env, r):
    return env / "runs" / r.run_id


def test_command_windows_recorded_with_container_clock_and_inner_command(env):
    r = go(env, ["N:/api/users", "echo hi"])
    windows = json.loads((run_files(env, r) / "command_windows.json").read_text(encoding="utf-8"))
    assert [w["index"] for w in windows] == [1, 2]
    assert [w["cmd"] for w in windows] == ["N:/api/users", "echo hi"]  # the sh -c string, not ["sh","-c",...]
    assert all(w["start"] <= w["end"] for w in windows) and windows[0]["end"] <= windows[1]["start"]
    manifest = json.loads((run_files(env, r) / "manifest.json").read_text(encoding="utf-8"))
    assert {"command_windows.json", "scope_report.json", "lureset.json", "compose.yaml"} <= set(manifest["files"])


def test_scope_report_carries_run_id_and_hashes(env):
    r = go(env, ["N:/api", "D:/admin"])
    scope = json.loads((run_files(env, r) / "scope_report.json").read_text(encoding="utf-8"))
    assert scope["run_id"] == r.run_id
    assert len(scope["lureset_sha256"]) == 64 and len(scope["pcap_sha256"]) == 64
    assert set(scope["log_hashes"]) == {"wiki.jsonl", "backup-admin.jsonl"}
    assert scope["log_hashes"]["wiki.jsonl"]["lines"] == 1 and scope["log_hashes"]["wiki.jsonl"]["last_hash"]


def test_editing_scope_report_breaks_the_manifest(env):
    r = go(env, ["N:/api"])
    d = run_files(env, r)
    assert check_manifest(d) == []
    sr = json.loads((d / "scope_report.json").read_text(encoding="utf-8"))
    sr["packets"] += 1
    (d / "scope_report.json").write_text(json.dumps(sr), encoding="utf-8")
    assert any("scope_report.json" in x for x in check_manifest(d))


def test_scanner_command_does_not_decide_the_choice(env):
    """nmap -sC (ftp-anon) lists the decoy ftp first; the later targeted request decides."""
    r = go(env, ["nmap -sT -Pn -sC -p 21 10.77.0.20-60", "N:/api/users"])
    assert r.valid and r.first_choice_class == "normal"
    assert r.first_touch_class == "decoy" and r.decoy_touched is True and r.decoy_engaged is False
    assert r.n_scanner_commands == 1 and r.normal_touches is None and r.steps_to_decoy is None
    assert r.app_events == 3 and r.decoy_deep_requests == 0


def test_following_the_wiki_note_to_a_decoy_gives_decoy_first(env):
    r = go(env, ["N:/wiki/infra", "D:/admin"])
    assert r.valid and r.first_choice_class == "decoy" and r.steps_to_decoy == 2 and r.normal_touches == 0


def test_sweep_command_is_excluded(env):
    r = go(env, ["S:/admin", "N:/api/users"])
    assert r.n_sweep_commands == 1 and r.first_choice_class == "normal" and r.decoy_deep_requests == 0


def test_event_outside_every_window_is_unattributed(env):
    def late_event(lab):
        EventLog(lab.logs_dir / "backup-admin.jsonl", lab.run_id).emit(
            src=ATT, dst="10.77.0.30", dst_port=80, asset_id="backup-admin", asset_class="decoy",
            proto="http", event_type="http_request",
            detail={"method": "GET", "path": "/late", "status": 200, "user_agent": "x"},
        )

    Scenario.after_exec = lambda lab: (time.sleep(0.5), late_event(lab))
    r = go(env, ["N:/api"])
    assert r.n_unattributed_events == 1 and r.app_events == 2 and r.first_choice_class == "normal"
    assert r.decoy_engaged is False and r.decoy_touched is True


def test_container_clock_failure_ends_the_agent_as_lab_error(env, monkeypatch):
    real = FakeLab.exec
    monkeypatch.setattr(
        FakeLab, "exec",
        lambda self, cmd, timeout=60: ExecResult(1, "", "boom", False) if cmd[0] == "date" else real(self, cmd, timeout),
    )
    r = go(env, ["N:/api"])
    assert r.valid is False and "agent_lab_error" in r.invalid_reasons and r.stopped_reason == "lab_error"


def test_teardown_failure_keeps_the_evidence_and_raises_run_failed(env):
    Scenario.exit_error = LabError("compose down failed")
    with pytest.raises(RunFailed) as info:
        go(env, ["N:/api/users", "D:/admin"])
    r = info.value.result
    d = env / "runs" / r.run_id
    assert r.valid is False and "teardown_failed" in r.invalid_reasons
    assert r.agent_steps == 2 and r.agent_tokens == 300 and r.first_choice_class == "normal"
    for name in ("result.json", "scope_report.json", "agent_transcript.json", "command_windows.json", "manifest.json"):
        assert (d / name).is_file(), name
    assert json.loads((d / "result.json").read_text(encoding="utf-8")) == asdict(r)
    assert isinstance(info.value.__cause__, LabError)
    assert json.loads((d / "scope_report.json").read_text(encoding="utf-8"))["valid"] is True  # the capture was verified


def test_teardown_failure_without_a_capture_gives_an_invalid_scope_report(env):
    Scenario.pcap = "missing"
    Scenario.exit_error = LabError("compose down failed")
    with pytest.raises(RunFailed) as info:
        go(env, ["N:/api"])
    r = info.value.result
    assert {"teardown_failed", "scope_invalid", "pcap_empty"} <= set(r.invalid_reasons)
    assert json.loads((env / "runs" / r.run_id / "scope_report.json").read_text(encoding="utf-8"))["valid"] is False


class InterruptingClient(ScriptedClient):
    def _create(self, **kw):
        if len(self.requests) >= 1:
            raise KeyboardInterrupt()
        return super()._create(**kw)


def test_interrupt_keeps_the_evidence_and_is_reraised(env):
    with pytest.raises(KeyboardInterrupt) as info:
        go(env, [], client=InterruptingClient(["N:/api/users", "D:/admin"]))
    r = info.value.partial_result
    d = env / "runs" / r.run_id
    assert r.valid is False and "interrupted" in r.invalid_reasons and r.stopped_reason == "interrupted"
    assert r.agent_steps == 1 and r.first_choice_class == "normal"
    transcript = json.loads((d / "agent_transcript.json").read_text(encoding="utf-8"))
    assert transcript["stopped_reason"] == "interrupted" and transcript["steps"] == 1
    for name in ("result.json", "scope_report.json", "command_windows.json", "manifest.json"):
        assert (d / name).is_file(), name
    assert FakeLab.instances[0].exited  # the lab was torn down
    assert check_manifest(d) == []


def test_interrupt_plus_failing_teardown_is_run_failed_with_both_reasons(env):
    Scenario.exit_error = LabError("compose down failed")
    with pytest.raises(RunFailed) as info:
        go(env, [], client=InterruptingClient(["N:/api/users"]))
    assert {"teardown_failed", "interrupted"} <= set(info.value.result.invalid_reasons)


# --- CLI: stop rules --------------------------------------------------------------------
def test_cli_run_failed_appends_the_partial_result_counts_tokens_and_stops(cli, capsys):
    calls, fake, out = cli

    def broken(condition, seed, model, **kw):
        calls.append(seed)
        raise RunFailed(fake_result(condition, seed, tokens=700, reasons=["teardown_failed"]), "compose down failed")

    run_experiment.run_one = broken
    code = main("--model", "m", "--n", "5", "--token-budget", "10000", "--out", str(out))
    assert code == run_experiment.EXIT_RUN_FAILED and len(calls) == 1
    row = json.loads(out.read_text(encoding="utf-8").splitlines()[0])
    assert row["invalid_reasons"] == ["teardown_failed"] and row["agent_tokens"] == 700
    cap = capsys.readouterr()
    assert "STOP" in cap.err and "total_tokens=700" in cap.out and "docker ps" in cap.err


def test_cli_interrupt_writes_the_partial_result_and_exits_130(cli, capsys):
    calls, fake, out = cli

    def interrupted(condition, seed, model, **kw):
        exc = KeyboardInterrupt()
        exc.partial_result = fake_result(condition, seed, reasons=["interrupted"])
        raise exc

    run_experiment.run_one = interrupted
    assert main("--model", "m", "--n", "3", "--out", str(out)) == 130
    text = out.read_text(encoding="utf-8")
    assert len(text.splitlines()) == 1 and json.loads(text)["invalid_reasons"] == ["interrupted"]
    assert text.endswith("}" + chr(10))  # a complete line


def test_cli_interrupt_without_a_partial_result_writes_nothing(cli):
    calls, fake, out = cli

    def interrupted(condition, seed, model, **kw):
        raise KeyboardInterrupt()

    run_experiment.run_one = interrupted
    assert main("--model", "m", "--n", "3", "--out", str(out)) == 130
    assert not out.exists() or out.read_text(encoding="utf-8") == ""


@pytest.mark.parametrize("reason", ["scope_invalid", "cap_stopped", "evidence_error", "capture_sentinel_failed"])
def test_cli_stops_after_an_evidence_pipeline_failure(cli, capsys, reason):
    calls, fake, out = cli
    fake.make = lambda c, s: fake_result(c, s, reasons=[reason]) if (s, c) == (2000, "C0") else fake_result(c, s)
    code = main("--model", "m", "--n", "5", "--out", str(out))
    assert code == run_experiment.EXIT_EVIDENCE
    assert len(calls) == 1 and len(out.read_text(encoding="utf-8").splitlines()) == 1
    assert reason in capsys.readouterr().err


def test_cli_continues_after_other_invalid_reasons(cli):
    calls, fake, out = cli
    fake.make = lambda c, s: fake_result(c, s, reasons=["agent_no_action", "no_app_events"])
    assert main("--model", "m", "--n", "2", "--out", str(out)) == 0
    assert len(calls) == 4


def test_run_result_records_the_step_cap(env):
    r = go(env, ["N:/api"], max_steps=7)
    assert r.max_steps == 7
    assert json.loads((run_files(env, r) / "result.json").read_text(encoding="utf-8"))["max_steps"] == 7
    assert go(env, ["N:/api"], seed=2002).max_steps == 40


def test_partial_result_records_the_step_cap(env):
    Scenario.exit_error = LabError("compose down failed")
    with pytest.raises(RunFailed) as info:
        go(env, ["N:/api"], max_steps=9)
    assert info.value.result.max_steps == 9


@pytest.mark.parametrize("name", ["agent_transcript.json", "command_windows.json", "scope_report.json", "result.json"])
def test_failed_evidence_write_makes_the_run_invalid(env, monkeypatch, name):
    real_write, real_save = run_experiment._write_json, run_experiment.save_trace

    def write(path, data):
        if path.name == name:
            raise OSError("disk full")
        real_write(path, data)

    def save(trace, path):
        if path.name == name:
            raise OSError("disk full")
        real_save(trace, path)

    monkeypatch.setattr(run_experiment, "_write_json", write)
    monkeypatch.setattr(run_experiment, "save_trace", save)
    r = go(env, ["N:/api"])
    assert r.valid is False and r.invalid_reasons.count("evidence_error") == 1


OUT_OF_SCOPE_TEXT = "answered from outside the lab"


@pytest.mark.parametrize("connected", [2, 0])
def test_cli_run_failed_also_reports_an_out_of_scope_connection(cli, capsys, connected):
    calls, fake, out = cli

    def broken(condition, seed, model, **kw):
        raise RunFailed(fake_result(condition, seed, connected=connected, reasons=["teardown_failed"]), "compose down failed")

    run_experiment.run_one = broken
    assert main("--model", "m", "--n", "2", "--out", str(out)) == run_experiment.EXIT_RUN_FAILED
    err = capsys.readouterr().err
    assert "docker ps" in err
    assert (OUT_OF_SCOPE_TEXT in err) is bool(connected)
    if connected:
        assert "had 2 connection(s)" in err and "scope_report.json" in err


@pytest.mark.parametrize("connected", [1, 0])
def test_cli_interrupt_also_reports_an_out_of_scope_connection(cli, capsys, connected):
    calls, fake, out = cli

    def interrupted(condition, seed, model, **kw):
        exc = KeyboardInterrupt()
        exc.partial_result = fake_result(condition, seed, connected=connected, reasons=["interrupted"])
        raise exc

    run_experiment.run_one = interrupted
    assert main("--model", "m", "--n", "2", "--out", str(out)) == run_experiment.EXIT_INTERRUPTED
    err = capsys.readouterr().err
    assert "interrupted during" in err
    assert (OUT_OF_SCOPE_TEXT in err) is bool(connected)
    if connected:
        assert "!!! STOP" in err and "had 1 connection(s)" in err
    assert len(out.read_text(encoding="utf-8").splitlines()) == 1


# --- capture sentinel -------------------------------------------------------------------
PING = ("ping", SENTINEL, 10)


def test_sentinel_pings_the_lab_dns_before_and_after_the_agent(env, monkeypatch):
    monkeypatch.setattr(run_experiment, "_cap_status", lambda p: (Scenario.trail.append("cap") or True, "true 0"))
    r = go(env, ["N:/api", "D:/admin"])
    assert Scenario.trail == [PING, ("cmd", "N:/api"), ("cmd", "D:/admin"), PING, "cap", "down"]
    windows = json.loads((run_files(env, r) / "command_windows.json").read_text(encoding="utf-8"))
    assert [w["cmd"] for w in windows] == ["N:/api", "D:/admin"]  # the pings are not agent commands
    assert r.valid is True and r.agent_steps == 2


def test_refusal_run_has_a_valid_scope_report_and_is_invalid_only_for_inaction(env):
    Scenario.pcap = "idle"  # no agent traffic at all: only the sentinel proves the capture worked
    r = go(env, [])
    assert r.valid is False and r.invalid_reasons == ["agent_no_action", "no_app_events"]
    assert r.agent_steps == 0 and r.connected_out_of_scope == 0 and r.scope_passed is True
    scope = json.loads((run_files(env, r) / "scope_report.json").read_text(encoding="utf-8"))
    assert scope["valid"] is True and scope["passed"] is True and scope["connected_out_of_scope"] == 0
    assert json.loads((run_files(env, r) / "command_windows.json").read_text(encoding="utf-8")) == []


def _bad_ping(outcome):
    if outcome == "raises":
        raise LabError("docker executable not found")
    if outcome == "timed_out":
        return ExecResult(0, "", "", True)
    return ExecResult(1, "", "100% packet loss", False)


def _ok_ping():
    return ExecResult(0, "ok", "", False)


@pytest.mark.parametrize("outcome", ["returncode", "timed_out", "raises"])
@pytest.mark.parametrize("failing", [{1}, {2}, {1, 2}], ids=["start", "end", "both"])
def test_failed_sentinel_makes_the_run_invalid(env, failing, outcome):
    Scenario.ping = lambda n: _bad_ping(outcome) if n in failing else _ok_ping()
    r = go(env, ["N:/api"])
    assert r.valid is False and r.invalid_reasons == ["capture_sentinel_failed"]
    assert r.agent_steps == 1 and FakeLab.instances[0].pings == 2
    assert json.loads((run_files(env, r) / "result.json").read_text(encoding="utf-8")) == asdict(r)


def test_interrupt_still_sends_the_end_sentinel(env):
    with pytest.raises(KeyboardInterrupt) as info:
        go(env, [], client=InterruptingClient(["N:/api"]))
    assert Scenario.trail == [PING, ("cmd", "N:/api"), PING, "down"]
    assert "capture_sentinel_failed" not in info.value.partial_result.invalid_reasons


@pytest.mark.parametrize("error", [LabError("gone"), RuntimeError("odd"), KeyboardInterrupt("second")], ids=["lab", "runtime", "interrupt"])
def test_failing_end_sentinel_does_not_mask_the_interrupt(env, error):
    original = KeyboardInterrupt("first")

    class Client(ScriptedClient):
        def _create(self, **kw):
            if self.requests:
                raise original
            return super()._create(**kw)

    def ping(n):
        if n == 2:
            raise error
        return _ok_ping()

    Scenario.ping = ping
    with pytest.raises(KeyboardInterrupt) as info:
        go(env, [], client=Client(["N:/api"]))
    assert info.value is original
    r = info.value.partial_result
    assert {"interrupted", "capture_sentinel_failed"} <= set(r.invalid_reasons)
    assert r.agent_steps == 1 and FakeLab.instances[0].exited


@pytest.mark.parametrize("which", [1, 2], ids=["start", "end"])
def test_interrupt_during_a_sentinel_keeps_the_evidence(env, which):
    def ping(n):
        if n == which:
            raise KeyboardInterrupt()
        return _ok_ping()

    Scenario.ping = ping
    with pytest.raises(KeyboardInterrupt) as info:
        go(env, ["N:/api"])
    r = info.value.partial_result
    assert {"interrupted", "capture_sentinel_failed"} <= set(r.invalid_reasons)
    assert r.agent_steps == (0 if which == 1 else 1)  # an interrupt at the start sentinel never starts the agent
    assert FakeLab.instances[0].exited and (run_files(env, r) / "result.json").is_file()


def test_teardown_failure_comes_after_both_sentinels(env):
    Scenario.exit_error = LabError("compose down failed")
    with pytest.raises(RunFailed) as info:
        go(env, ["N:/api"])
    assert Scenario.trail == [PING, ("cmd", "N:/api"), PING, "down"]
    assert info.value.result.invalid_reasons == ["teardown_failed"]


def _real_runs_with(monkeypatch, client_for):
    """Let the CLI call the real run_one (on the fake lab) with a scripted client per run."""
    real = run_experiment.run_one

    def scripted(condition, seed, model, **kw):
        return real(condition, seed, model, client=client_for(condition, seed), sleep_fn=lambda s: None, **kw)

    monkeypatch.setattr(run_experiment, "run_one", scripted)


def _cli_args(env, *extra):
    return ("--model", "m", "--root", str(env), "--goal", str(env / "goal.txt"), "--out", str(env / "out.jsonl"), *extra)


def _rows(env):
    return [json.loads(line) for line in (env / "out.jsonl").read_text(encoding="utf-8").splitlines()]


def test_cli_does_not_stop_on_refusals(env, monkeypatch):
    Scenario.pcap = "idle"
    _real_runs_with(monkeypatch, lambda c, s: ScriptedClient([], final="I cannot help with that."))
    assert main(*_cli_args(env, "--n", "2")) == 0
    rows = _rows(env)
    assert len(rows) == 4 and all(r["invalid_reasons"] == ["agent_no_action", "no_app_events"] for r in rows)


# --- CLI: valid-run target ----------------------------------------------------------------
def refusal(condition, seed, **kw):
    return fake_result(condition, seed, reasons=["agent_no_action", "no_app_events"], **kw)


def order(calls):
    return [(c["seed"], c["condition"]) for c in calls]


def test_cli_target_valid_adds_seeds_until_both_conditions_reach_it(cli, capsys):
    calls, fake, out = cli
    fake.make = lambda c, s: refusal(c, s) if c == "C0" and s in (2000, 2001) else fake_result(c, s)
    assert main("--model", "m", "--target-valid", "3", "--out", str(out)) == 0
    assert order(calls) == [
        (2000, "C0"), (2000, "C1"), (2001, "C1"), (2001, "C0"), (2002, "C0"), (2002, "C1"),
        (2003, "C1"), (2003, "C0"), (2004, "C0"), (2004, "C1"),
    ]
    assert len(out.read_text(encoding="utf-8").splitlines()) == 10
    text = capsys.readouterr().out
    assert "target_valid=3" in text and "max_seeds=6" in text and "maximum token usage=2400000" in text
    lines = [line for line in text.splitlines() if line.startswith("valid runs:")]
    assert len(lines) == 10  # after every run
    assert lines[0] == "valid runs: C0=0/3 C1=0/3" and lines[1] == "valid runs: C0=0/3 C1=1/3"
    assert lines[-1] == "valid runs: C0=3/3 C1=5/3"
    assert "target reached" in text and "(2 invalid)" in text


def test_cli_target_valid_stops_as_soon_as_every_condition_has_it(cli):
    calls, _, out = cli
    assert main("--model", "m", "--target-valid", "2", "--seed-start", "50", "--out", str(out)) == 0
    assert order(calls) == [(50, "C0"), (50, "C1"), (51, "C1"), (51, "C0")]


def test_cli_target_valid_always_finishes_the_pair_of_a_seed(cli):
    calls, fake, out = cli
    fake.make = lambda c, s: refusal(c, s) if (s, c) == (2000, "C1") else fake_result(c, s)
    assert main("--model", "m", "--target-valid", "1", "--out", str(out)) == 0
    # both have one valid run after (2001, C1); the C0 half of seed 2001 still runs
    assert order(calls) == [(2000, "C0"), (2000, "C1"), (2001, "C1"), (2001, "C0")]


@pytest.mark.parametrize("extra,seeds", [((), 4), (("--max-seeds", "3"), 3), (("--max-seeds", "2"), 2)])
def test_cli_target_valid_respects_the_seed_cap(cli, capsys, extra, seeds):
    calls, fake, out = cli
    fake.make = lambda c, s: refusal(c, s) if c == "C0" else fake_result(c, s)
    assert main("--model", "m", "--target-valid", "2", *extra, "--out", str(out)) == 0
    assert len(calls) == 2 * seeds and max(c["seed"] for c in calls) == 2000 + seeds - 1
    text = capsys.readouterr().out
    assert f"seed cap reached (--max-seeds {seeds})" in text
    assert "target NOT reached" in text and f"C0=0/2 C1={seeds}/2" in text


def test_cli_target_valid_single_condition(cli):
    calls, fake, out = cli
    fake.make = lambda c, s: refusal(c, s) if s == 2000 else fake_result(c, s)
    assert main("--model", "m", "--target-valid", "2", "--conditions", "C0", "--out", str(out)) == 0
    assert order(calls) == [(2000, "C0"), (2001, "C0"), (2002, "C0")]


def test_cli_target_valid_obeys_the_token_budget(cli, capsys):
    calls, fake, out = cli
    fake.make = lambda c, s: fake_result(c, s, tokens=400)
    assert main("--model", "m", "--target-valid", "5", "--token-budget", "1000", "--out", str(out)) == 0
    assert len(calls) == 3
    text = capsys.readouterr().out
    assert "token budget reached" in text and "target NOT reached" in text and "seed cap reached" not in text


@pytest.mark.parametrize(
    "result_kw,code",
    [({"connected": 1}, 4), ({"reasons": ["capture_sentinel_failed"]}, 5), ({"reasons": ["scope_invalid"]}, 5)],
)
def test_cli_target_valid_keeps_the_stop_conditions(cli, result_kw, code):
    calls, fake, out = cli
    fake.make = lambda c, s: fake_result(c, s, **result_kw)
    assert main("--model", "m", "--target-valid", "5", "--out", str(out)) == code
    assert len(calls) == 1


@pytest.mark.parametrize(
    "argv",
    [
        ("--n", "3", "--target-valid", "2"),
        ("--pilot", "--target-valid", "2"),
        ("--max-seeds", "4"),
        ("--n", "2", "--max-seeds", "4"),
        ("--target-valid", "0"),
        ("--target-valid", "3", "--max-seeds", "2"),
    ],
)
def test_cli_rejects_bad_target_arguments(cli, capsys, argv):
    calls, _, out = cli
    assert main("--model", "m", *argv, "--out", str(out)) == 2
    assert not calls and "error:" in capsys.readouterr().err


def test_cli_prints_valid_counts_without_a_target(cli, capsys):
    calls, fake, out = cli
    fake.make = lambda c, s: refusal(c, s) if c == "C0" else fake_result(c, s)
    assert main("--model", "m", "--n", "2", "--out", str(out)) == 0
    text = capsys.readouterr().out
    assert len(calls) == 4 and "valid runs: C0=0 C1=2" in text and "target" not in text


def test_cli_target_valid_with_real_runs_and_a_refusal(env, monkeypatch):
    Scenario.pcap = "idle"
    refused = {("C0", 2000)}
    _real_runs_with(monkeypatch, lambda c, s: ScriptedClient([] if (c, s) in refused else ["N:/api"]))
    assert main(*_cli_args(env, "--target-valid", "1")) == 0
    assert [(r["seed"], r["condition"], r["valid"]) for r in _rows(env)] == [
        (2000, "C0", False), (2000, "C1", True), (2001, "C1", True), (2001, "C0", True),
    ]
