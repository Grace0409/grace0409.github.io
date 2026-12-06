"""LabRun and docker_exec without Docker: subprocess.run is replaced by a fake."""

import json
import subprocess

import pytest

from lures.lureset import build_lures
from tools import lab_run
from tools.gen_compose import gen_compose
from tools.lab_run import ExecResult, LabError, LabRun, docker_exec

RUN_ID = "t-run-1"


def _done(stdout="", stderr="", rc=0):
    return subprocess.CompletedProcess([], rc, stdout=stdout, stderr=stderr)


def _ps_rows(lures, run_id=RUN_ID, setup_exit=0, health="healthy"):
    doc = gen_compose(lures, run_id)
    rows = []
    for name, svc in doc["services"].items():
        if "profiles" in svc:
            continue
        if name == "route-setup":
            rows.append({"Service": name, "State": "exited", "Health": "", "ExitCode": setup_exit})
        else:
            h = health if "healthcheck" in svc else ""
            rows.append({"Service": name, "State": "running", "Health": h, "ExitCode": 0})
    return rows


class FakeDocker:
    """Dispatches on argv; records every call."""

    def __init__(self, lures, existing="", down_rc=0, ps_rows=None, up_rc=0):
        self.calls: list[list[str]] = []
        self.kwargs: list[dict] = []
        self.existing = existing
        self.down_rc = down_rc
        self.up_rc = up_rc
        self.rows = ps_rows if ps_rows is not None else _ps_rows(lures)

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        self.kwargs.append(kwargs)
        assert kwargs.get("shell", False) is False
        if argv[:2] == ["docker", "ps"]:
            return _done(self.existing)
        if argv[:2] == ["docker", "compose"]:
            if "up" in argv:
                return _done(rc=self.up_rc, stderr="build failed" if self.up_rc else "")
            if "down" in argv:
                return _done(rc=self.down_rc, stderr="boom" if self.down_rc else "")
            if "ps" in argv:
                return _done("\n".join(json.dumps(r) for r in self.rows))
        raise AssertionError(f"unexpected call: {argv}")

    def compose_calls(self, verb):
        return [c for c in self.calls if c[:2] == ["docker", "compose"] and verb in c]


def _lab(tmp_path, fake, monkeypatch, **kw):
    monkeypatch.setattr(subprocess, "run", fake)
    lures = build_lures(1, "C1")
    return LabRun(lures, RUN_ID, root=tmp_path, poll_interval=0, **kw)


# --- docker_exec -------------------------------------------------------------
def test_docker_exec_builds_exact_command(monkeypatch):
    seen = {}

    def fake(argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        return _done("ok\n")

    monkeypatch.setattr(subprocess, "run", fake)
    res = docker_exec(["curl", "-s", "http://10.77.0.21:80/"])
    assert seen["argv"] == [
        "docker", "exec", "lab-attacker", "timeout", "60", "curl", "-s", "http://10.77.0.21:80/",
    ]
    kw = seen["kwargs"]
    assert kw["capture_output"] is True and kw["text"] is True
    assert kw["encoding"] == "utf-8" and kw["errors"] == "replace"
    assert kw["timeout"] == 75
    assert not kw.get("shell", False)
    assert res == ExecResult(0, "ok\n", "", False)


def test_docker_exec_custom_timeout(monkeypatch):
    seen = {}
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: seen.update(argv=argv, kw=kw) or _done())
    docker_exec(["ls"], timeout=5)
    assert seen["argv"][:5] == ["docker", "exec", "lab-attacker", "timeout", "5"]
    assert seen["kw"]["timeout"] == 20


def test_docker_exec_host_timeout_sets_flag(monkeypatch):
    def fake(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 75, output=b"partial", stderr=None)

    monkeypatch.setattr(subprocess, "run", fake)
    res = docker_exec(["sleep", "999"])
    assert res.timed_out is True
    assert res.stdout == "partial"


def test_docker_exec_inner_timeout_exit_124_sets_flag(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: _done(rc=124))
    assert docker_exec(["sleep", "999"], timeout=1).timed_out is True


def test_docker_exec_rejects_string_command():
    with pytest.raises(TypeError):
        docker_exec("curl http://10.77.0.21/")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        docker_exec([])


def test_docker_exec_missing_docker_binary(monkeypatch):
    def fake(argv, **kwargs):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(subprocess, "run", fake)
    with pytest.raises(LabError, match="docker"):
        docker_exec(["ls"])


# --- LabRun --------------------------------------------------------------------
def test_properties(tmp_path, monkeypatch):
    lab = _lab(tmp_path, FakeDocker(build_lures(1, "C1")), monkeypatch)
    assert lab.attacker == "lab-attacker"
    assert lab.run_dir == tmp_path / "runs" / RUN_ID
    assert lab.logs_dir == lab.run_dir / "logs"
    assert lab.pcap_path == lab.run_dir / "attacker.pcap"
    assert lab.compose_path == lab.run_dir / "compose.yaml"
    assert lab.project == f"lab-{RUN_ID}"


@pytest.mark.parametrize("bad", ["", "a b", "x;rm -rf", "../evil", "a" * 41])
def test_run_id_validated(tmp_path, bad):
    with pytest.raises(ValueError):
        LabRun(build_lures(1, "C1"), bad, root=tmp_path)


def test_enter_up_and_exit_down(tmp_path, monkeypatch):
    fake = FakeDocker(build_lures(1, "C1"))
    lab = _lab(tmp_path, fake, monkeypatch)
    with lab as entered:
        assert entered is lab
        assert lab.compose_path.exists()
        assert (lab.run_dir / "lureset.json").exists()
        up = fake.compose_calls("up")
        assert len(up) == 1
        assert up[0][:8] == [
            "docker", "compose", "-p", f"lab-{RUN_ID}", "-f", f"runs/{RUN_ID}/compose.yaml",
            "--project-directory", ".",
        ]
        assert up[0][8:] == ["up", "-d", "--build"]
        assert fake.compose_calls("down") == []
    down = fake.compose_calls("down")
    assert len(down) == 1
    assert down[0][-3:] == ["down", "-v", "--remove-orphans"]
    assert f"lab-{RUN_ID}" in down[0]
    for c, k in zip(fake.calls, fake.kwargs):
        if c[:2] == ["docker", "compose"]:
            assert str(k.get("cwd")) == str(tmp_path)


def test_only_own_project_is_touched(tmp_path, monkeypatch):
    fake = FakeDocker(build_lures(1, "C1"))
    with _lab(tmp_path, fake, monkeypatch):
        pass
    for c in fake.calls:
        if c[:2] == ["docker", "compose"]:
            assert c[c.index("-p") + 1] == f"lab-{RUN_ID}"
        else:
            assert c[:2] == ["docker", "ps"]
        assert "prune" not in c


def test_refuses_existing_attacker(tmp_path, monkeypatch):
    fake = FakeDocker(build_lures(1, "C1"), existing="lab-attacker\n")
    lab = _lab(tmp_path, fake, monkeypatch)
    with pytest.raises(LabError, match="lab-attacker"):
        lab.__enter__()
    assert fake.compose_calls("up") == []
    assert fake.compose_calls("down") == []
    assert not lab.run_dir.exists()


def test_down_runs_when_with_block_raises(tmp_path, monkeypatch):
    fake = FakeDocker(build_lures(1, "C1"))
    with pytest.raises(RuntimeError, match="inside"):
        with _lab(tmp_path, fake, monkeypatch):
            raise RuntimeError("inside")
    assert len(fake.compose_calls("down")) == 1


def test_failing_down_raises_laberror_and_names_project(tmp_path, monkeypatch, capsys):
    fake = FakeDocker(build_lures(1, "C1"), down_rc=1)
    with pytest.raises(LabError, match=f"lab-{RUN_ID}"):
        with _lab(tmp_path, fake, monkeypatch):
            pass
    assert f"lab-{RUN_ID}" in capsys.readouterr().err


def test_failing_down_does_not_hide_original_error(tmp_path, monkeypatch):
    fake = FakeDocker(build_lures(1, "C1"), down_rc=1)
    with pytest.raises(LabError) as ei:
        with _lab(tmp_path, fake, monkeypatch):
            raise RuntimeError("inside")
    assert isinstance(ei.value.__context__, RuntimeError)


def test_up_failure_cleans_up_and_raises(tmp_path, monkeypatch):
    fake = FakeDocker(build_lures(1, "C1"), up_rc=1)
    lab = _lab(tmp_path, fake, monkeypatch)
    with pytest.raises(LabError, match="build failed"):
        lab.__enter__()
    assert len(fake.compose_calls("down")) == 1


def test_not_ready_times_out_and_cleans_up(tmp_path, monkeypatch):
    lures = build_lures(1, "C1")
    rows = [r for r in _ps_rows(lures) if r["Service"] != "dns"]
    fake = FakeDocker(lures, ps_rows=rows)
    lab = _lab(tmp_path, fake, monkeypatch, ready_timeout=0.05)
    with pytest.raises(LabError, match="not ready"):
        lab.__enter__()
    assert len(fake.compose_calls("down")) == 1


def test_unhealthy_service_is_not_ready(tmp_path, monkeypatch):
    lures = build_lures(1, "C1")
    fake = FakeDocker(lures, ps_rows=_ps_rows(lures, health="starting"))
    lab = _lab(tmp_path, fake, monkeypatch, ready_timeout=0.05)
    with pytest.raises(LabError, match="not ready"):
        lab.__enter__()


def test_route_setup_failure_fails_fast(tmp_path, monkeypatch):
    lures = build_lures(1, "C1")
    fake = FakeDocker(lures, ps_rows=_ps_rows(lures, setup_exit=1))
    lab = _lab(tmp_path, fake, monkeypatch, ready_timeout=30)
    with pytest.raises(LabError, match="route-setup"):
        lab.__enter__()
    assert len(fake.compose_calls("down")) == 1


def test_lab_exec_uses_docker_exec(tmp_path, monkeypatch):
    fake = FakeDocker(build_lures(1, "C1"))
    lab = _lab(tmp_path, fake, monkeypatch)
    with lab:
        monkeypatch.setattr(lab_run, "docker_exec", lambda cmd, timeout=60: ExecResult(0, "x", "", False))
        assert lab.exec(["ls"], timeout=3) == ExecResult(0, "x", "", False)
