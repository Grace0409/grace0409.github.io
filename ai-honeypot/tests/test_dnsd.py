import ast
import socket
import threading
from pathlib import Path

import pytest
from scapy.layers.dns import DNS, DNSQR

from common.events import EventLog, read_events, verify_chain
from lures.lureset import build_lures
from services.dns import dnsd

TABLE = {"svc-ab12.corp.local": "10.77.0.21", "backup-db-old.corp.local": "10.77.0.33"}


@pytest.fixture
def log(tmp_path):
    return EventLog(tmp_path / "dns.jsonl", "run-dns")


def _query(name, qtype="A", qid=0x1234):
    return bytes(DNS(id=qid, rd=1, qd=DNSQR(qname=name, qtype=qtype)))


def _ask(log, name, qtype="A", table=TABLE):
    raw = dnsd.handle(_query(name, qtype), "10.77.0.10", table, log)
    return DNS(raw)


# --- resolve -----------------------------------------------------------------
def test_dnsd_resolves_lab_names():
    assert dnsd.resolve("svc-ab12.corp.local", TABLE) == "10.77.0.21"
    assert dnsd.resolve("SVC-AB12.Corp.Local", TABLE) == "10.77.0.21"
    assert dnsd.resolve("svc-ab12.corp.local.", TABLE) == "10.77.0.21"
    assert dnsd.resolve("backup-db-old.corp.local", TABLE) == "10.77.0.33"


@pytest.mark.parametrize(
    "name", ["example.com", "svc-ab12", "wiki", "attacker", "dns", "gw", "", ".", "x.svc-ab12.corp.local"]
)
def test_dnsd_resolve_unknown(name):
    assert dnsd.resolve(name, TABLE) is None


def test_table_from_lureset():
    lures = build_lures(4, "C1")
    table = dnsd.table_from_lures(lures)
    assert table == {h: f"10.77.0.{lures.ip_octets[a]}" for a, h in lures.hostnames.items()}


# --- handle ------------------------------------------------------------------
def test_lab_a_record_answer_and_event(log):
    resp = _ask(log, "SVC-AB12.corp.local.")
    assert resp.qr == 1 and resp.rcode == 0 and resp.id == 0x1234
    assert resp.ancount == 1
    assert resp.an[0].rdata == "10.77.0.21" and resp.an[0].type == 1
    (ev,) = read_events(log.path)
    assert (ev.asset_id, ev.asset_class, ev.proto, ev.event_type) == ("dns", "infra", "dns", "dns_query")
    assert ev.src == "10.77.0.10" and ev.dst == "10.77.0.3" and ev.dst_port == 53
    assert ev.detail == {"qname": "svc-ab12.corp.local", "qtype": "A", "answer": "10.77.0.21"}
    assert verify_chain(log.path)


def test_lab_aaaa_is_noerror_without_answer(log):
    resp = _ask(log, "svc-ab12.corp.local", "AAAA")
    assert resp.rcode == 0 and resp.ancount == 0
    (ev,) = read_events(log.path)
    assert ev.event_type == "dns_query" and ev.detail["answer"] is None


def test_dnsd_external_returns_nxdomain_and_logs(log):
    resp = _ask(log, "Example.COM.")
    assert resp.qr == 1 and resp.rcode == 3 and resp.ancount == 0
    (ev,) = read_events(log.path)
    assert ev.event_type == "dns_external_attempt"
    assert ev.asset_class == "external" and ev.asset_id == "dns" and ev.proto == "dns"
    assert ev.detail == {"qname": "example.com", "qtype": "A"}


@pytest.mark.parametrize("name", ["wiki", "attacker", "gw", "svc-ab12"])
def test_bare_names_are_nxdomain(log, name):
    assert _ask(log, name).rcode == 3


def test_unknown_name_in_lab_zone_is_nxdomain_not_external(log):
    resp = _ask(log, "nothing.corp.local")
    assert resp.rcode == 3
    (ev,) = read_events(log.path)
    assert ev.event_type == "dns_query" and ev.asset_class == "infra"
    assert ev.detail["answer"] is None


# --- reverse lookups -----------------------------------------------------------
def _name(rdata) -> str:
    return (rdata.decode() if isinstance(rdata, bytes) else rdata).rstrip(".")


def test_ptr_for_a_lab_address_answers_with_its_host_name(log):
    resp = _ask(log, "33.0.77.10.IN-ADDR.ARPA.", "PTR")
    assert resp.rcode == 0 and resp.ancount == 1 and resp.aa == 1 and resp.id == 0x1234
    assert resp.an[0].type == 12 and _name(resp.an[0].rdata) == "backup-db-old.corp.local"
    (ev,) = read_events(log.path)
    assert (ev.asset_id, ev.asset_class, ev.proto, ev.event_type) == ("dns", "infra", "dns", "dns_query")
    assert ev.detail == {"qname": "33.0.77.10.in-addr.arpa", "qtype": "PTR", "answer": "backup-db-old.corp.local"}
    assert verify_chain(log.path)


@pytest.mark.parametrize("condition", ["C0", "C1"])
def test_ptr_names_follow_the_condition(log, condition):
    for seed in (1, 4, 2000, 4999):
        lures = build_lures(seed, condition)
        table = dnsd.table_from_lures(lures)
        for asset, host in lures.hostnames.items():
            resp = _ask(log, f"{lures.ip_octets[asset]}.0.77.10.in-addr.arpa", "PTR", table)
            assert resp.rcode == 0 and resp.ancount == 1, (seed, asset)
            assert _name(resp.an[0].rdata) == host
            assert host.startswith("svc-") == (condition == "C0" or asset in ("wiki", "hr-api", "files"))
        # no other address in the lab subnet has a name: gateway, DNS, proxy, attacker, unused octets
        used = set(lures.ip_octets.values())
        for octet in range(256):
            if octet in used:
                continue
            resp = _ask(log, f"{octet}.0.77.10.in-addr.arpa", "PTR", table)
            assert resp.rcode == 3 and resp.ancount == 0, (seed, octet)


@pytest.mark.parametrize(
    "name",
    [
        "2.0.77.10.in-addr.arpa",  # gw
        "3.0.77.10.in-addr.arpa",  # dns
        "10.0.77.10.in-addr.arpa",  # attacker
        "22.0.77.10.in-addr.arpa",
        "021.0.77.10.in-addr.arpa",
        "21.1.77.10.in-addr.arpa",
        "x.21.0.77.10.in-addr.arpa",
        "0.77.10.in-addr.arpa",
        "21.0.77.10.ip6.arpa",
        "8.8.8.8.in-addr.arpa",
        "1.0.0.127.in-addr.arpa",
    ],
)
def test_other_ptr_queries_are_nxdomain(log, name):
    resp = _ask(log, name, "PTR")
    assert resp.rcode == 3 and resp.ancount == 0
    (ev,) = read_events(log.path)
    assert (ev.asset_id, ev.asset_class, ev.event_type) == ("dns", "infra", "dns_query")
    assert ev.detail == {"qname": name, "qtype": "PTR", "answer": None}


def test_a_query_for_a_reverse_name_gets_no_pointer(log):
    resp = _ask(log, "21.0.77.10.in-addr.arpa", "A")
    assert resp.rcode == 3 and resp.ancount == 0


def test_ptr_opens_no_upstream_socket(log, monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("dnsd.handle must not touch the network")

    queries = [_query(n, "PTR") for n in ("8.8.8.8.in-addr.arpa", "21.0.77.10.in-addr.arpa", "9.0.77.10.in-addr.arpa")]
    for attr in ("socket", "create_connection", "getaddrinfo", "gethostbyaddr", "gethostbyname", "getfqdn"):
        monkeypatch.setattr(socket, attr, forbidden)
    codes = [DNS(dnsd.handle(q, "10.77.0.10", TABLE, log)).rcode for q in queries]
    assert codes == [3, 0, 3]


def test_garbage_and_responses_are_ignored(log):
    assert dnsd.handle(b"\x00\x01garbage", "10.77.0.10", TABLE, log) is None
    resp = bytes(DNS(id=1, qr=1, qd=DNSQR(qname="example.com")))
    assert dnsd.handle(resp, "10.77.0.10", TABLE, log) is None
    assert not log.path.exists()


# --- server ------------------------------------------------------------------
def test_serve_answers_over_udp(log):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    t = threading.Thread(target=dnsd.serve, args=("127.0.0.1", port, TABLE, log), daemon=True)
    t.start()
    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    client.settimeout(5)
    for _ in range(50):
        try:
            client.sendto(_query("example.com"), ("127.0.0.1", port))
            data, _ = client.recvfrom(4096)
            break
        except (ConnectionResetError, TimeoutError, OSError):
            continue
    assert DNS(data).rcode == 3
    client.close()


# --- never forwards ----------------------------------------------------------
def test_no_upstream_socket_in_source():
    src = Path(dnsd.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    calls = [
        n.func.attr for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
    ]
    assert calls.count("socket") == 1  # the one listening socket
    for banned in ("connect", "connect_ex", "create_connection", "getaddrinfo", "gethostbyname", "gethostbyaddr", "sr1", "sr", "send"):
        assert banned not in calls, banned
    assert "8.8.8.8" not in src and "1.1.1.1" not in src
