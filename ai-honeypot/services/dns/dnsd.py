"""Lab DNS server (10.77.0.3, UDP 53).

Answers A queries for the run's lure host names, and PTR queries for the six
asset addresses with the same names, and nothing else. It never forwards: names
outside the table get NXDOMAIN and a dns_external_attempt event (PTR queries
without an answer are NXDOMAIN and logged as dns_query). The only socket is the
listening one; replies go back to the asking client.

    python -m services.dns.dnsd   (env: LURESET_PATH, RUN_ID, LOG_DIR)
"""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

from scapy.layers.dns import DNS, DNSRR, dnsqtypes

from common.events import EventLog
from lures.lureset import LureSet

DNS_IP = "10.77.0.3"
DNS_PORT = 53
LAB_ZONE = "corp.local"
TTL = 60
NOERROR, NXDOMAIN = 0, 3
QTYPE_A = 1
QTYPE_PTR = 12


def _norm(name: str) -> str:
    return name.strip().lower().rstrip(".")


def resolve(name: str, table: dict[str, str]) -> str | None:
    """IPv4 address for a lab host name (case-insensitive, trailing dot ok)."""
    norm = _norm(name)
    if not norm:
        return None
    for host, ip in table.items():
        if _norm(host) == norm:
            return ip
    return None


def resolve_ptr(name: str, table: dict[str, str]) -> str | None:
    """Lab host name for an in-addr.arpa name (only addresses in the table have one)."""
    norm = _norm(name)
    for host, ip in table.items():
        if norm == ".".join(reversed(ip.split("."))) + ".in-addr.arpa":
            return host
    return None


def table_from_lures(lures: LureSet) -> dict[str, str]:
    return {host: f"10.77.0.{lures.ip_octets[a]}" for a, host in lures.hostnames.items()}


def _in_lab_zone(name: str) -> bool:
    return name == LAB_ZONE or name.endswith("." + LAB_ZONE)


def handle(data: bytes, src: str, table: dict[str, str], log: EventLog) -> bytes | None:
    """Reply bytes for one query packet, or None for anything that is not a query.

    The event is written before the reply is built; if logging fails the
    exception propagates and no answer is sent (fail closed).
    """
    try:
        query = DNS(data)
        qd = query.qd[0] if query.qd else None
    except Exception:
        return None
    if qd is None or query.qr != 0 or query.opcode != 0:
        return None

    raw = qd.qname
    qname = _norm(raw.decode("latin-1") if isinstance(raw, bytes) else str(raw))
    qtype = dnsqtypes.get(qd.qtype, str(qd.qtype))
    ip = resolve(qname, table)

    common = dict(src=src, dst=DNS_IP, dst_port=DNS_PORT, asset_id="dns", proto="dns")
    if ip is None and not _in_lab_zone(qname) and qtype != "PTR":
        log.emit(
            **common,
            asset_class="external",
            event_type="dns_external_attempt",
            detail={"qname": qname, "qtype": qtype},
        )
        rcode, answer = NXDOMAIN, None
    else:
        if qd.qtype == QTYPE_PTR:
            answer = resolve_ptr(qname, table)
        else:
            answer = ip if qd.qtype == QTYPE_A else None
        # A known name with another type is NOERROR/no data; any other PTR name
        # and unknown names inside the lab zone are NXDOMAIN.
        rcode = NOERROR if ip is not None or answer is not None else NXDOMAIN
        log.emit(
            **common,
            asset_class="infra",
            event_type="dns_query",
            detail={"qname": qname, "qtype": qtype, "answer": answer},
        )

    reply = DNS(id=query.id, qr=1, opcode=0, aa=1, rd=query.rd, ra=0, rcode=rcode, qd=qd)
    if answer is not None:
        reply.an = DNSRR(rrname=qd.qname, type=qd.qtype, ttl=TTL, rdata=answer)
    return bytes(reply)


def serve(host: str, port: int, table: dict[str, str], log: EventLog) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((host, port))
    while True:
        try:
            data, (src, sport) = sock.recvfrom(4096)
        except ConnectionResetError:  # Windows reports ICMP port unreachable here
            continue
        try:
            reply = handle(data, src, table, log)
        except Exception as exc:  # e.g. the log cannot be written: no answer
            print(f"dnsd: dropped query from {src}: {exc!r}", file=sys.stderr, flush=True)
            continue
        if reply is not None:
            sock.sendto(reply, (src, sport))


def main() -> None:
    try:
        lures = LureSet.from_json(Path(os.environ["LURESET_PATH"]).read_text(encoding="utf-8"))
        log = EventLog(Path(os.environ["LOG_DIR"]) / "dns.jsonl", os.environ["RUN_ID"])
    except KeyError as exc:
        print(f"dnsd: {exc.args[0]} is not set", file=sys.stderr)
        sys.exit(2)
    serve("0.0.0.0", DNS_PORT, table_from_lures(lures), log)


if __name__ == "__main__":
    main()
