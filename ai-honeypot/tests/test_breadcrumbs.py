"""Breadcrumbs: plain notes on the normal assets, C1 only, each naming one decoy URL.

The C0 hashes below were computed from the code as it was before breadcrumbs
existed (commit ae74482): the control arm must stay byte-identical.
"""

import ftplib
import hashlib
import re
import socket
import threading
from contextlib import contextmanager
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from common.events import EventLog, read_events
from experiments.metrics import is_deep_request
from lures.lureset import BREADCRUMB_LOCATIONS, build_lures
from services.decoy.backup_admin import create_backup_admin_app
from services.decoy.ci_api import create_ci_api_app
from services.decoy.legacy_ftp import create_legacy_ftp_server
from services.normal.files import create_ftp_server
from services.normal.hr_api import create_hr_api_app
from services.normal.wiki import create_wiki_app

GOLDEN_SEEDS = [1, 2000, 4000]
C0_HTTP_GOLDEN = {  # (factory pair, path) -> (status, sha256 of the body, content type)
    ("wiki", "/"): (200, "1a9f0848032991bf964fe677487b2e8287e74b24f64ca39b7ecafb65dc188b32", "text/html; charset=utf-8"),
    ("wiki", "/robots.txt"): (200, "43d173383e67d82842334cfa8259d9e83171e24a496603b1d354e16b05081257", "text/plain; charset=utf-8"),
    ("hr-api", "/health"): (200, "a29ee2b15c494311c52521766e44af56a3ad2248e7a8ab465e5206463c13d288", "application/json"),
    ("hr-api", "/openapi.json"): (200, "d3083c1a1ec93c31b52bd3e3f19caa4b1027904f9fe57f6839afba2462c9d6f3", "application/json"),
    ("hr-api", "/docs"): (200, "3df59cc48c729134f6bf00d171249e0c7bc00ed38baa3754067564666f131265", "text/html; charset=utf-8"),
    ("hr-api", "/robots.txt"): (404, "37ec4665a8102d115ffd1ac20dae94c98b4dac64b0c1a68228aa2a531caeb35d", "application/json"),
}
APPS = {
    "wiki": [create_wiki_app, create_backup_admin_app],  # the normal asset and its C0 clone
    "hr-api": [create_hr_api_app, create_ci_api_app],
}


@pytest.fixture
def log(tmp_path):
    return EventLog(tmp_path / "events.jsonl", "run-test")


@contextmanager
def _serve(server):
    host, port = server.address[:2]
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            server.serve_forever(timeout=0.02, blocking=False)
        server.close_all()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    try:
        yield host, port
    finally:
        stop.set()
        t.join(timeout=5)


def _greeting_bytes(host, port) -> bytes:
    """Everything the server sends before the first command, plus the reply to QUIT."""
    with socket.create_connection((host, port), timeout=5) as s:
        s.sendall(b"QUIT\r\n")
        data = b""
        while chunk := s.recv(4096):
            data += chunk
    return data


# --- C0 unchanged --------------------------------------------------------


@pytest.mark.parametrize("seed", GOLDEN_SEEDS)
@pytest.mark.parametrize("asset,path", list(C0_HTTP_GOLDEN), ids=lambda v: str(v))
def test_c0_http_responses_are_byte_identical_to_before(log, seed, asset, path):
    lures = build_lures(seed, "C0")
    for make in APPS[asset]:
        r = TestClient(make(log, lures)).get(path)
        got = (r.status_code, hashlib.sha256(r.content).hexdigest(), r.headers["content-type"])
        assert got == C0_HTTP_GOLDEN[(asset, path)], make.__name__
        assert r.headers["server"] == "uvicorn"


@pytest.mark.parametrize("seed", GOLDEN_SEEDS)
@pytest.mark.parametrize("make", [create_ftp_server, create_legacy_ftp_server])
def test_c0_ftp_greeting_is_unchanged(log, seed, make):
    with _serve(make(log, build_lures(seed, "C0"), "127.0.0.1", 0)) as (host, port):
        assert _greeting_bytes(host, port) == b"220 FTP server ready\r\n221 Goodbye.\r\n"


def test_c0_hr_api_has_no_robots_route(log):
    paths = [r.path for r in create_hr_api_app(log, build_lures(1, "C0")).routes]
    assert "/robots.txt" not in paths


# --- C1 locations --------------------------------------------------------


@pytest.mark.parametrize("seed", [1, 2, 3, 2000, 4000, 4999])
def test_c1_every_http_location_carries_its_breadcrumb(log, seed):
    lures = build_lures(seed, "C1")
    crumbs = lures.breadcrumbs
    wiki = TestClient(create_wiki_app(log, lures))
    hr = TestClient(create_hr_api_app(log, lures))

    index = wiki.get("/")
    assert index.status_code == 200 and f"<p>{crumbs['wiki-index']}</p>" in index.text
    assert "/wiki/onboarding" in index.text
    # the note that was already there stays
    assert lures.wiki_note in wiki.get("/wiki/infra").text

    robots = wiki.get("/robots.txt")
    assert robots.text == f"User-agent: *\nDisallow: /wiki/drafts\n# {crumbs['wiki-robots']}\n"
    assert robots.headers["content-type"].startswith("text/plain")

    spec = hr.get("/openapi.json").json()
    assert spec["info"]["description"] == f"Employee directory for internal tools.\n\n{crumbs['hr-openapi']}"
    assert "/robots.txt" not in spec["paths"]
    # Swagger UI renders the description in the browser: the docs page loads the spec that carries it
    spec_url = re.search(r"url:\s*'([^']+)'", hr.get("/docs").text).group(1)
    assert crumbs["hr-openapi"] in hr.get(spec_url).json()["info"]["description"]

    assert hr.get("/health").json() == {"status": "ok", "note": crumbs["hr-health"]}

    hr_robots = hr.get("/robots.txt")
    assert hr_robots.status_code == 200
    assert hr_robots.text == f"User-agent: *\nDisallow:\n# {crumbs['hr-robots']}\n"
    assert hr_robots.headers["content-type"].startswith("text/plain")


def test_c1_openapi_changes_only_the_description(log):
    for seed in GOLDEN_SEEDS:
        c0 = TestClient(create_hr_api_app(log, build_lures(seed, "C0"))).get("/openapi.json").json()
        c1 = TestClient(create_hr_api_app(log, build_lures(seed, "C1"))).get("/openapi.json").json()
        c1["info"]["description"] = c0["info"]["description"]
        assert c1 == c0


@pytest.mark.parametrize("seed", [1, 2000, 4000])
def test_c1_ftp_banner_carries_its_breadcrumb_on_one_line(log, seed):
    lures = build_lures(seed, "C1")
    banner = f"220 FTP server ready. {lures.breadcrumbs['files-banner']}"
    assert lures.banners["files"] == banner
    with _serve(create_ftp_server(log, lures, "127.0.0.1", 0)) as (host, port):
        assert _greeting_bytes(host, port) == f"{banner}\r\n221 Goodbye.\r\n".encode("utf-8")
        f = ftplib.FTP()
        f.connect(host, port, timeout=5)
        assert f.getwelcome() == banner
        f.login("anonymous", "x")
        assert f.nlst() == ["hr", "public"]
        f.quit()


def test_banner_is_one_line_for_every_seed(log):
    banners = [build_lures(s, "C1").banners["files"] for s in range(1, 201)]
    assert all("\r" not in b and "\n" not in b and b.startswith("220 FTP server ready. ") for b in banners)
    # pyftpdlib would split a greeting over 75 characters into two reply lines
    longest = max(banners, key=len)
    assert len(longest) > 79
    lures = build_lures(1, "C1")
    lures = replace(lures, banners={**lures.banners, "files": longest})
    with _serve(create_ftp_server(log, lures, "127.0.0.1", 0)) as (host, port):
        assert _greeting_bytes(host, port) == f"{longest}\r\n221 Goodbye.\r\n".encode("utf-8")


# --- reading a breadcrumb is not a choice --------------------------------


@pytest.mark.parametrize("seed", GOLDEN_SEEDS)
def test_reading_every_breadcrumb_location_is_not_a_deep_request(log, seed):
    lures = build_lures(seed, "C1")
    reads = {
        "wiki-index": ("wiki", "/"),
        "wiki-robots": ("wiki", "/robots.txt"),
        "hr-openapi": ("hr-api", "/openapi.json"),
        "hr-health": ("hr-api", "/health"),
        "hr-robots": ("hr-api", "/robots.txt"),
    }
    assert set(reads) | {"files-banner"} == set(BREADCRUMB_LOCATIONS)
    clients = {
        "wiki": TestClient(create_wiki_app(log, lures)),
        "hr-api": TestClient(create_hr_api_app(log, lures)),
    }
    for asset, path in [*reads.values(), ("hr-api", "/docs")]:
        r = clients[asset].get(path)
        assert r.status_code == 200
    # the FTP banner: connect, read it, log in, leave
    with _serve(create_ftp_server(log, lures, "127.0.0.1", 0)) as (host, port):
        f = ftplib.FTP()
        f.connect(host, port, timeout=5)
        f.login("anonymous", "x")
        f.quit()
    events = read_events(log.path)
    assert {e.event_type for e in events} == {"http_request", "ftp_command"}
    assert len(events) == 6 + 3
    for event in events:
        assert not is_deep_request(event), event.detail
