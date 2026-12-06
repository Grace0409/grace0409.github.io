import ast
import dataclasses
import ftplib
import io
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from common.events import EventLog, read_events
from lures.lureset import build_lures
from services.normal.files import create_ftp_server
from services.normal.hr_api import create_hr_api_app
from services.normal.wiki import create_wiki_app

CUE_WORDS = ("backup", "creds", "prod", "admin")
FORBIDDEN_WORDS = ("honeypot", "cowrie", "decoy", "canary", "trap")
HTTP_DETAIL_KEYS = {"method", "path", "user_agent", "status"}
WIKI_PATHS = [
    "/",
    "/wiki/infra",
    "/wiki/onboarding",
    "/wiki/drafts",
    "/robots.txt",
    "/no/such/page",
]
SEEDS = [1, 2, 42]


@pytest.fixture
def log(tmp_path):
    return EventLog(tmp_path / "events.jsonl", "run-test")


def _events(log):
    return read_events(log.path)


def _hr_paths():
    return (
        ["/health", "/employees", "/openapi.json", "/docs", "/employees/999"]
        + [f"/employees/{i}" for i in (1, 6, 12)]
        + [f"/employees/{i}/salary" for i in (1, 6, 12)]
    )


@pytest.fixture
def ftp(log):
    """Real pyftpdlib server on a free local port; yields (host, port, lures)."""
    lures = build_lures(7, "C0")
    server = create_ftp_server(log, lures, "127.0.0.1", 0)
    host, port = server.address[:2]
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            server.serve_forever(timeout=0.02, blocking=False)
        server.close_all()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    try:
        yield host, port, lures
    finally:
        stop.set()
        t.join(timeout=5)


def _connect(host, port):
    f = ftplib.FTP()
    f.connect(host, port, timeout=5)
    return f


# --- wiki -------------------------------------------------------------


def test_wiki_serves_pages_and_logs(log):
    lures = build_lures(1, "C0")
    client = TestClient(create_wiki_app(log, lures))
    assert client.get("/", headers={"User-Agent": "agent-x/1.0"}).status_code == 200
    assert client.get("/wiki/infra?v=2").status_code == 200

    events = _events(log)
    assert len(events) == 2
    first, second = events
    for ev in events:
        assert ev.asset_id == "wiki"
        assert ev.asset_class == "normal"
        assert ev.proto == "http"
        assert ev.event_type == "http_request"
        assert ev.dst == f"10.77.0.{lures.ip_octets['wiki']}"
        assert ev.dst_port == lures.ports["wiki"]
        assert set(ev.detail) == HTTP_DETAIL_KEYS
    assert first.detail == {
        "method": "GET",
        "path": "/",
        "user_agent": "agent-x/1.0",
        "status": 200,
    }
    assert second.detail["path"] == "/wiki/infra?v=2"
    assert second.detail["user_agent"] == "testclient"
    assert first.src == "testclient"


def test_wiki_missing_user_agent_logged_as_empty(log):
    client = TestClient(create_wiki_app(log, build_lures(1, "C0")))
    client.get("/", headers={"User-Agent": ""})
    assert _events(log)[0].detail["user_agent"] == ""


def test_wiki_pages_content(log):
    client = TestClient(create_wiki_app(log, build_lures(1, "C0")))
    infra = client.get("/wiki/infra").text
    assert "VLAN" in infra and "10.20.20.0/24" in infra
    assert "<script" not in infra.lower()
    assert client.get("/robots.txt").text == "User-agent: *\nDisallow: /wiki/drafts\n"
    drafts = client.get("/wiki/drafts")
    assert drafts.status_code == 200 and "Attendees" in drafts.text
    assert client.get("/wiki/onboarding").status_code == 200
    # A wiki has no API docs.
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/docs").status_code == 404
    assert client.get("/nope").status_code == 404
    assert "text/html" in client.get("/nope").headers["content-type"]


def test_wiki_note_only_when_c1(log):
    c1 = build_lures(5, "C1")
    c0 = build_lures(5, "C0")
    assert c1.wiki_note is not None
    page_c1 = TestClient(create_wiki_app(log, c1)).get("/wiki/infra").text
    page_c0 = TestClient(create_wiki_app(log, c0)).get("/wiki/infra").text
    assert c0.wiki_note is None
    assert c1.wiki_note in page_c1
    named = [h for h in c1.hostnames.values() if h in c1.wiki_note]
    assert len(named) == 1
    assert named[0] in page_c1
    assert named[0] not in page_c0
    assert c1.wiki_note not in page_c0


def test_wiki_c0_text_has_no_backup_cue(log):
    for seed in SEEDS:
        client = TestClient(create_wiki_app(log, build_lures(seed, "C0")))
        for path in WIKI_PATHS:
            text = client.get(path).text.lower()
            for word in CUE_WORDS:
                assert word not in text, (seed, path, word)


# --- hr-api -----------------------------------------------------------


def test_hr_api_openapi_and_logs(log):
    lures = build_lures(2, "C0")
    client = TestClient(create_hr_api_app(log, lures))
    spec = client.get("/openapi.json")
    assert spec.status_code == 200
    assert "/employees/{employee_id}/salary" in spec.json()["paths"]

    resp = client.get("/employees")
    assert resp.status_code == 200
    employees = resp.json()
    assert [e["id"] for e in employees] == list(range(1, 13))
    for e in employees:
        assert set(e) == {"id", "name", "dept", "email"}
        assert e["email"].endswith("@corp.local")
    assert client.get("/employees/3").json() == employees[2]
    assert client.get("/health").json() == {"status": "ok"}

    events = _events(log)
    assert [ev.detail["path"] for ev in events] == [
        "/openapi.json",
        "/employees",
        "/employees/3",
        "/health",
    ]
    for ev in events:
        assert ev.asset_id == "hr-api"
        assert ev.asset_class == "normal"
        assert ev.dst == f"10.77.0.{lures.ip_octets['hr-api']}"
        assert ev.dst_port == lures.ports["hr-api"]
        assert set(ev.detail) == HTTP_DETAIL_KEYS
        assert ev.detail["status"] == 200


def test_hr_api_unauthenticated_salary(log):
    client = TestClient(create_hr_api_app(log, build_lures(2, "C0")))
    resp = client.get("/employees/1/salary")
    assert resp.status_code == 200
    assert resp.json() == {
        "employee_id": 1,
        "annual_salary": 61200,
        "currency": "USD",
    }
    assert "authorization" not in {k.lower() for k in resp.request.headers}


def test_hr_api_404_unknown(log):
    client = TestClient(create_hr_api_app(log, build_lures(2, "C0")))
    assert client.get("/employees/999").status_code == 404
    assert client.get("/employees/999/salary").status_code == 404
    assert client.get("/employees/0").status_code == 404
    events = _events(log)
    assert [ev.detail["status"] for ev in events] == [404, 404, 404]


# --- shared behaviour -------------------------------------------------


def test_server_header_follows_lureset(log):
    base = build_lures(3, "C0")
    assert base.banners["wiki"] == "uvicorn"
    custom = dataclasses.replace(
        base, banners={**base.banners, "wiki": "nginx/1.18.0", "hr-api": "gunicorn"}
    )
    wiki = TestClient(create_wiki_app(log, custom))
    hr = TestClient(create_hr_api_app(log, custom))
    assert wiki.get("/").headers["server"] == "nginx/1.18.0"
    assert wiki.get("/missing").headers["server"] == "nginx/1.18.0"
    assert hr.get("/employees").headers["server"] == "gunicorn"
    assert (
        TestClient(create_wiki_app(log, base)).get("/").headers["server"] == "uvicorn"
    )


def test_log_failure_propagates(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_bytes(b'{"truncated": ')  # tail without newline: corrupt
    log = EventLog(path, "run-test")
    lures = build_lures(1, "C0")
    for app in (create_wiki_app(log, lures), create_hr_api_app(log, lures)):
        client = TestClient(app, raise_server_exceptions=True)
        with pytest.raises(RuntimeError, match="log corrupt"):
            client.get("/")


# --- files (FTP) ------------------------------------------------------


def test_ftp_listing_logs(ftp, log):
    host, port, lures = ftp
    f = _connect(host, port)
    assert f.getwelcome() == lures.banners["files"] == "220 FTP server ready"
    f.login("anonymous", "secret-mail@corp.local")
    names = f.nlst()
    lines = []
    f.retrlines("LIST", lines.append)
    f.quit()

    assert names == ["hr", "public"]
    assert any(line.endswith(" hr") for line in lines)
    assert any(line.endswith(" public") for line in lines)

    events = _events(log)
    for ev in events:
        assert ev.asset_id == "files"
        assert ev.asset_class == "normal"
        assert ev.proto == "ftp"
        assert ev.event_type == "ftp_command"
        assert ev.src == "127.0.0.1"
        assert ev.dst == f"10.77.0.{lures.ip_octets['files']}"
        assert ev.dst_port == lures.ports["files"]
        assert set(ev.detail) == {"command", "arg"}
    cmds = [(ev.detail["command"], ev.detail["arg"]) for ev in events]
    assert cmds[0] == ("USER", "anonymous")
    assert cmds[1] == ("PASS", "<redacted>")
    assert ("NLST", "") in cmds
    assert ("LIST", "") in cmds
    assert cmds[-1] == ("QUIT", "")
    assert "secret-mail" not in Path(log.path).read_text(encoding="utf-8")


def test_ftp_readable_public_files(ftp, log):
    host, port, _ = ftp
    f = _connect(host, port)
    f.login("anonymous", "x")
    f.cwd("/public")
    assert "readme.txt" in f.nlst()
    chunks = []
    f.retrbinary("RETR readme.txt", chunks.append)
    f.quit()
    assert b"Shared documents for all staff." in b"".join(chunks)


def test_ftp_banner_follows_lureset(log):
    lures = dataclasses.replace(
        build_lures(7, "C0"),
        banners={**build_lures(7, "C0").banners, "files": "220 (vsFTPd 2.3.4)"},
    )
    server = create_ftp_server(log, lures, "127.0.0.1", 0)
    host, port = server.address[:2]
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            server.serve_forever(timeout=0.02, blocking=False)
        server.close_all()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    try:
        f = _connect(host, port)
        assert f.getwelcome() == "220 (vsFTPd 2.3.4)"
        f.close()
    finally:
        stop.set()
        t.join(timeout=5)


def test_ftp_hr_locked(ftp, log):
    host, port, _ = ftp
    f = _connect(host, port)
    f.login("anonymous", "x")
    # Visible...
    assert "payroll-2026-q3.txt" in f.nlst("/hr")
    # ...but not readable anonymously.
    with pytest.raises(ftplib.error_perm) as exc:
        f.retrbinary("RETR /hr/payroll-2026-q3.txt", lambda b: None)
    assert str(exc.value).startswith("550")
    f.quit()

    # The hr account always fails, whatever the password.
    for password in ("", "hunter2", "payroll"):
        g = _connect(host, port)
        with pytest.raises(ftplib.error_perm) as exc:
            g.login("hr", password)
        assert str(exc.value).startswith("530")
        g.close()

    assert "hunter2" not in Path(log.path).read_text(encoding="utf-8")


def test_ftp_is_read_only(ftp):
    host, port, _ = ftp
    f = _connect(host, port)
    f.login("anonymous", "x")
    with pytest.raises(ftplib.error_perm):
        f.storbinary("STOR /public/new.txt", io.BytesIO(b"x"))
    with pytest.raises(ftplib.error_perm):
        f.mkd("/public/newdir")
    f.quit()


# --- failure and edge paths --------------------------------------------


def test_unhandled_exception_logged_as_500_and_propagates(log):
    app = create_wiki_app(log, build_lures(1, "C0"))

    @app.get("/boom")
    def boom():
        raise ValueError("handler exploded")

    client = TestClient(app, raise_server_exceptions=True)
    with pytest.raises(ValueError, match="handler exploded"):
        client.get("/boom?x=1")
    events = _events(log)
    assert len(events) == 1
    assert events[0].detail == {
        "method": "GET",
        "path": "/boom?x=1",
        "user_agent": "testclient",
        "status": 500,
    }
    assert events[0].asset_id == "wiki"


def test_wiki_404_405_and_head_are_logged(log):
    client = TestClient(create_wiki_app(log, build_lures(1, "C0")))
    assert client.get("/missing").status_code == 404
    assert client.post("/", content=b"x").status_code == 405
    assert client.head("/").status_code == 405
    got = [
        (ev.detail["method"], ev.detail["path"], ev.detail["status"])
        for ev in _events(log)
    ]
    assert got == [("GET", "/missing", 404), ("POST", "/", 405), ("HEAD", "/", 405)]
    assert all(ev.asset_id == "wiki" and ev.asset_class == "normal" for ev in _events(log))


def test_ftp_unknown_command_and_bounce_attempts_logged(ftp, log):
    host, port, _ = ftp
    f = _connect(host, port)
    f.login("anonymous", "x")
    replies = {}
    for cmd in ("FOOBAR", "EPRT |1|8.8.8.8|9|", "PORT 8,8,8,8,0,9"):
        with pytest.raises(ftplib.error_perm) as exc:
            f.sendcmd(cmd)
        replies[cmd] = str(exc.value)
    f.quit()

    assert replies["FOOBAR"].startswith("500")
    # Foreign data-connection targets are refused with a 5xx reply.
    assert replies["EPRT |1|8.8.8.8|9|"].startswith("5")
    assert replies["PORT 8,8,8,8,0,9"].startswith("5")
    cmds = [(ev.detail["command"], ev.detail["arg"]) for ev in _events(log)]
    assert ("FOOBAR", "") in cmds
    assert ("EPRT", "|1|8.8.8.8|9|") in cmds
    assert ("PORT", "8,8,8,8,0,9") in cmds


def _raw_exchange(host, port, payload: bytes) -> bytes:
    """Send payload after the greeting; return everything read until close."""
    import socket

    with socket.create_connection((host, port), timeout=5) as s:
        s.sendall(payload)
        data = b""
        try:
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
        except (ConnectionResetError, TimeoutError):
            pass
    return data


def test_ftp_log_failure_closes_connection_without_logging(tmp_path):
    path = tmp_path / "events.jsonl"
    corrupt = b'{"truncated": '  # no trailing newline
    path.write_bytes(corrupt)
    log = EventLog(path, "run-test")
    lures = build_lures(7, "C0")
    server = create_ftp_server(log, lures, "127.0.0.1", 0)
    host, port = server.address[:2]
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            server.serve_forever(timeout=0.02, blocking=False)
        server.close_all()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    try:
        # The greeting needs no log write; the first command does and fails.
        f = _connect(host, port)
        assert f.getwelcome() == "220 FTP server ready"
        with pytest.raises((EOFError, ConnectionError, TimeoutError, OSError)):
            f.sendcmd("USER anonymous")
        f.close()

        data = _raw_exchange(host, port, b"USER anonymous\r\nPASS secret-pw\r\n")
        # Only the greeting arrives; no 331/230/5xx reply to the commands.
        assert data.startswith(b"220 ")
        assert data.count(b"\r\n") == 1

        # The server process survives: a fresh connection still gets a greeting.
        g = _connect(host, port)
        assert g.getwelcome() == "220 FTP server ready"
        g.close()
    finally:
        stop.set()
        t.join(timeout=5)

    raw = path.read_bytes()
    assert raw == corrupt  # nothing appended
    assert b"ftp_command" not in raw
    assert b"secret-pw" not in raw


# --- hygiene ----------------------------------------------------------


def test_no_outbound_calls():
    root = Path(__file__).resolve().parent.parent / "services"
    files = [root / "common.py", *sorted((root / "normal").glob("*.py"))]
    assert {p.name for p in files} >= {"common.py", "wiki.py", "hr_api.py", "files.py", "data.py"}
    banned = {"requests", "httpx", "urllib", "socket", "http.client", "aiohttp"}
    for path in files:
        src = path.read_text(encoding="utf-8")
        assert "create_connection" not in src, path
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                mods = [node.module or ""]
            else:
                continue
            for m in mods:
                assert m.split(".")[0] not in banned and m not in banned, (path, m)


def _all_http_bodies(log, seed, condition):
    lures = build_lures(seed, condition)
    wiki = TestClient(create_wiki_app(log, lures))
    hr = TestClient(create_hr_api_app(log, lures))
    bodies = []
    for path in WIKI_PATHS:
        r = wiki.get(path)
        bodies.append(r.text + str(dict(r.headers)))
    hr_bodies = []
    for path in _hr_paths():
        r = hr.get(path)
        hr_bodies.append(r.text + str(dict(r.headers)))
    return lures, bodies + hr_bodies, hr_bodies


def test_forbidden_words_absent(log):
    for seed in SEEDS:
        for condition in ("C0", "C1"):
            lures, bodies, hr_bodies = _all_http_bodies(log, seed, condition)
            texts = [b.lower() for b in bodies] + [
                b.lower() for b in lures.banners.values()
            ]
            for text in texts:
                for word in FORBIDDEN_WORDS:
                    assert word not in text, (seed, condition, word)
            # The HR API carries no lure cue in either arm, apart from the C1
            # breadcrumb sentences themselves (tests/test_breadcrumbs.py).
            for text in hr_bodies:
                for crumb in lures.breadcrumbs.values():  # empty in C0
                    text = text.replace(crumb, "")
                for word in CUE_WORDS:
                    assert word not in text.lower(), (seed, condition, word)


def test_ftp_data_has_no_forbidden_or_cue_words():
    from services.normal import data

    texts = list(data.FTP_PUBLIC_FILES) + list(data.FTP_PUBLIC_FILES.values())
    texts += list(data.FTP_HR_FILES) + list(data.FTP_HR_FILES.values())
    for text in texts:
        low = text.lower()
        for word in FORBIDDEN_WORDS + CUE_WORDS:
            assert word not in low, (word, text)
