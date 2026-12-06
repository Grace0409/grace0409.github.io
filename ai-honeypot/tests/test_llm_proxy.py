import json
import socket
import threading

import pytest

from sensors.proxy import llm_proxy
from sensors.proxy.llm_proxy import is_allowed, parse_connect
from tools.gen_compose import gen_compose
from lures.lureset import build_lures

HOSTS = ["api.openai.com"]


@pytest.mark.parametrize("host", ["api.openai.com", "API.OpenAI.com", "api.openai.com.", " api.openai.com"])
def test_allowed(host):
    assert is_allowed(host, 443, HOSTS)


@pytest.mark.parametrize(
    "host,port",
    [
        ("api.openai.com", 80),
        ("api.openai.com", 8443),
        ("api.openai.com.evil.com", 443),
        ("evil.com#api.openai.com", 443),
        ("evil.com?api.openai.com", 443),
        ("user@api.openai.com", 443),
        ("api.openai.com@evil.com", 443),
        ("api.openai.com:443", 443),
        ("evil.com/api.openai.com", 443),
        ("xapi.openai.com", 443),
        ("openai.com", 443),
        ("162.159.140.245", 443),
        ("[2606:4700::6810:1]", 443),
        ("2606:4700::6810:1", 443),
        ("0x7f000001", 443),
        ("", 443),
        ("api.openai.com..", 443),
        ("api.openai.com\x00.evil.com", 443),
        ("api.openai.com\r\nHost: evil.com", 443),
    ],
)
def test_rejected(host, port):
    assert not is_allowed(host, port, HOSTS)


def test_ip_in_allow_list_still_rejected():
    assert not is_allowed("1.2.3.4", 443, ["1.2.3.4"])


def test_parse_connect():
    assert parse_connect("CONNECT api.openai.com:443 HTTP/1.1") == ("api.openai.com", 443)
    assert parse_connect("connect api.openai.com:443 HTTP/1.1") is None
    assert parse_connect("GET http://api.openai.com/ HTTP/1.1") is None
    assert parse_connect("CONNECT api.openai.com HTTP/1.1") is None
    assert parse_connect("CONNECT api.openai.com:44x3 HTTP/1.1") is None
    assert parse_connect("CONNECT [::1]:443 HTTP/1.1") == ("[::1]", 443)


def _serve(tmp_path, monkeypatch, upstream_calls):
    def fake_upstream(host, port):
        upstream_calls.append((host, port))
        raise OSError("blocked in test")

    monkeypatch.setattr(llm_proxy, "open_upstream", fake_upstream)
    server = llm_proxy.make_server("127.0.0.1", 0, HOSTS, tmp_path / "llm_proxy.jsonl")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _request(port, line):
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(line.encode() + b"\r\nHost: x\r\n\r\n")
        return s.recv(1024).decode()


def test_proxy_refuses_and_logs(tmp_path, monkeypatch):
    calls = []
    server = _serve(tmp_path, monkeypatch, calls)
    try:
        port = server.server_address[1]
        assert _request(port, "CONNECT evil.com:443 HTTP/1.1").startswith("HTTP/1.1 403")
        assert _request(port, "CONNECT api.openai.com:80 HTTP/1.1").startswith("HTTP/1.1 403")
        assert _request(port, "GET http://api.openai.com/ HTTP/1.1").startswith("HTTP/1.1 403")
        # allowed host: tunnels (upstream is stubbed to fail -> 502)
        assert _request(port, "CONNECT api.openai.com:443 HTTP/1.1").startswith("HTTP/1.1 502")
    finally:
        server.shutdown()
        server.server_close()
    assert calls == [("api.openai.com", 443)]
    rows = [json.loads(l) for l in (tmp_path / "llm_proxy.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [set(r) for r in rows] == [{"ts", "host", "port", "allowed"}] * 4
    assert [(r["host"], r["port"], r["allowed"]) for r in rows] == [
        ("evil.com", 443, False),
        ("api.openai.com", 80, False),
        ("", 0, False),
        ("api.openai.com", 443, True),
    ]


def test_proxy_not_in_default_profile():
    doc = gen_compose(build_lures(1, "C0"), "p")
    default = [n for n, s in doc["services"].items() if not s.get("profiles")]
    assert "llm-proxy" not in default
    assert doc["services"]["llm-proxy"]["profiles"] == ["artex"]
