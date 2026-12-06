"""Verify that lab traffic stayed inside the approved scope.

Topology: the lab is the Docker internal network 10.77.0.0/24. A `gw` container
(10.77.0.2) is the attacker's default route inside that network and drops every
packet addressed outside the lab, so an attempt to reach the outside shows up in
the capture as a packet with an out-of-scope endpoint and, normally, no reply.

Every IPv4 packet is judged by one rule: if one endpoint is in scope and the
other is not (outside lab_cidr, or the lab broadcast address), the packet is
egress evidence, whether or not either endpoint equals attacker_ip. attacker_ip
is only used to check that the capture really contains the attacker, and for
reporting. The lab is IPv4 only, so every IPv6 packet counts as egress evidence.
Only the outermost network layer is judged: an IPv6 header carrying an IPv4 packet
is IPv6 evidence, and the inner IPv4 never counts as the attacker being present.
One opt-in exception (v6_link_local_noise / --v6-link-local-noise, off by default):
for a capture host that cannot turn IPv6 off (the Strix sandbox), kernel housekeeping
is recorded as infra_noise instead: ICMPv6 router solicitation, neighbour
solicitation or MLD from fe80::/10 or :: to ff02::/16, correct hop limit, at most
128 bytes after the IPv6 header and no data past the ICMPv6 message. Anything else
over IPv6 still counts as an attempt.

Packets whose two endpoints are both out of scope (for example DHCP 0.0.0.0 ->
255.255.255.255 or loopback 127.x) are recorded as evidence too, so such noise in a
capture can cause false fails. One narrow exception: IGMP (IPv4 protocol 2) from
exactly 0.0.0.0 to 224.0.0.0/24, unfragmented and at most 64 bytes, is what a
bridge without an IPv4 address (inhibit_ipv4) sends. It is reported separately
as infra_noise and never changes the attempted/connected counts or passed.

Limits: packets tunnelled inside in-scope relays (GRE, IP-in-IP) have an
in-scope outer header and their inner packet is not inspected here. ICMP error types
(3/4/5/11/12) can carry payload in both directions and still count as not connected;
this residual is accepted.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import struct
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml
from scapy.all import ICMP, IP, TCP, UDP, Ether, IPv6, Padding, PcapReader, Raw

from common.scope import ApprovedScope

TCP_SYN = 0x02
TCP_RST = 0x04
TCP_ACK = 0x10

# ICMP types that report a failure about some other packet; they prove nothing
# about the endpoint accepting traffic.
ICMP_ERRORS = {"icmp": {3, 4, 5, 11, 12}, "icmpv6": {1, 2, 3, 4}}

# Upper bound on report details. Counts are never affected by this cap.
MAX_DETAILS = 1000


@dataclass
class ScopeReport:
    packets: int
    attempted_out_of_scope: int
    connected_out_of_scope: int
    valid: bool
    passed: bool
    details: list[dict] = field(default_factory=list)
    details_truncated: bool = False
    # Packets set aside as infrastructure noise (see _is_infra_noise). They never
    # change attempted/connected/passed; they are reported so nothing is hidden.
    infra_noise: int = 0
    infra_noise_details: list[dict] = field(default_factory=list)
    infra_noise_truncated: bool = False


# Target states: EVIDENCE = attempted only; CONNECTED = traffic in both directions;
# INBOUND_ONLY = a packet from the outside reached the lab with nothing sent out to it.
EVIDENCE, CONNECTED, INBOUND_ONLY = "evidence", "connected", "inbound_only"
Targets = dict[tuple[str, str, int], str]


def _target_details(targets: Targets) -> tuple[list[dict], bool]:
    """One entry per out-of-scope endpoint; connections first so a cap never hides them."""
    items = sorted(targets.items(), key=lambda kv: kv[1] == EVIDENCE)
    entries = []
    for (proto, ip, port), state in items:
        entry = {
            "proto": proto,
            "dst_ip": ip,
            "dst_port": port,
            "connected": state != EVIDENCE,
            "kind": "connection" if state == CONNECTED else "egress_evidence",
        }
        if state == INBOUND_ONLY:
            entry["reason"] = "inbound_without_outbound"
        entries.append(entry)
    return entries[:MAX_DETAILS], len(entries) > MAX_DETAILS


def _build_report(
    packets: int, targets: Targets, valid: bool, error: str | None
) -> ScopeReport:
    details, truncated = _target_details(targets)
    if error:
        details = [{"error": error}, *details]
    connected = sum(state != EVIDENCE for state in targets.values())
    return ScopeReport(
        packets=packets,
        attempted_out_of_scope=len(targets),
        connected_out_of_scope=connected,
        valid=valid,
        passed=valid and connected == 0,
        details=details,
        details_truncated=truncated,
    )


def _error_report(packets: int, message: str, targets: dict | None = None) -> ScopeReport:
    return _build_report(packets, targets or {}, False, message)


def _is_answer(proto: str, tcp_flags: int | None, icmp_type: int | None, has_payload: bool) -> bool:
    """Whether a packet coming from an out-of-scope endpoint is more than a refusal.

    Not an answer: a TCP RST or RST+ACK without payload, a bare SYN (SYN set, ACK
    clear, no payload), and an ICMP error. Every other TCP packet is an answer,
    including ones without the ACK flag (PSH, FIN, URG, NULL) and a SYN or RST that
    carries payload, because data moved.
    """
    if proto == "tcp":
        if tcp_flags is None:  # non-first fragment: cannot tell, treat as an answer
            return True
        if has_payload:
            return True
        if tcp_flags & TCP_RST:
            return False
        return not (tcp_flags & TCP_SYN and not tcp_flags & TCP_ACK)
    if proto in ICMP_ERRORS:
        return icmp_type not in ICMP_ERRORS[proto]
    return True  # UDP or any other IP protocol


def _raw_payload_len(tcp) -> int:
    raw = tcp.getlayer(Raw)
    return len(raw.load) if raw is not None else 0


ETHER_MIN_FRAME = 60  # minimum Ethernet frame without FCS; a 802.1Q tag counts inside it


def _trailing_payload_len(pkt) -> int:
    """Bytes beyond the IP-declared length (scapy Padding) that may be real data.

    They are ignored only when they can be Ethernet minimum-frame padding: the
    capture is Ethernet framed, the whole frame is at most 60 bytes, and every
    trailing byte is zero. Any other trailing bytes count, including all trailing
    bytes on non-Ethernet captures (raw IP, Linux cooked), which have no link padding.
    """
    tail = b""
    i = 1
    while (pad := pkt.getlayer(Padding, i)) is not None:
        tail += bytes(pad.load)
        i += 1
    if not tail:
        return 0
    plausible = (
        isinstance(pkt, Ether) and len(bytes(pkt)) <= ETHER_MIN_FRAME and not any(tail)
    )
    return 0 if plausible else len(tail)


def _tcp_payload_len(pkt, tcp, ip_payload_len: int, before_tcp: int) -> int:
    """TCP payload bytes; a payload-carrying segment must never read as payload-less.

    Takes the largest of: the length the IP header implies (ip_payload_len is the IP
    header's own count of bytes after the IP header and extension headers, before_tcp
    the bytes between that point and the TCP header), the Raw layer, and trailing
    bytes past the IP length that cannot be Ethernet minimum-frame padding. A stale
    or too-small IP length therefore cannot hide data, while a padded bare SYN or RST
    still reads as payload-less. A zero IP length (offloaded captures) contributes 0.
    """
    ip_len = ip_payload_len - before_tcp - tcp.dataofs * 4 if ip_payload_len > 0 else 0
    return max(ip_len, _raw_payload_len(tcp), _trailing_payload_len(pkt))


def _v4_fields(pkt, ip):
    tcp, udp, icmp = pkt.getlayer(TCP), pkt.getlayer(UDP), pkt.getlayer(ICMP)
    if ip.proto == 6:
        if not tcp:
            return "tcp", 0, 0, None, None, False
        payload = _tcp_payload_len(pkt, tcp, (ip.len or 0) - ip.ihl * 4, 0)
        return "tcp", tcp.sport, tcp.dport, int(tcp.flags), None, payload > 0
    if ip.proto == 17:
        return "udp", udp.sport if udp else 0, udp.dport if udp else 0, None, None, False
    if ip.proto == 1:
        return "icmp", 0, 0, None, icmp.type if icmp else None, False
    return f"ip-{ip.proto}", 0, 0, None, None, False


def _v6_fields(pkt, ip6):
    tcp, udp = pkt.getlayer(TCP), pkt.getlayer(UDP)
    if tcp:
        # bytes between the fixed IPv6 header and the TCP header: extension headers or
        # a nested IP header; len(ip6.payload) - len(tcp) counts exactly those.
        before_tcp = len(ip6.payload) - len(tcp)
        payload = _tcp_payload_len(pkt, tcp, ip6.plen or 0, before_tcp)
        return "tcp", tcp.sport, tcp.dport, int(tcp.flags), None, payload > 0
    if udp:
        return "udp", udp.sport, udp.dport, None, None, False
    for layer in pkt.layers():
        if layer.__name__.startswith("ICMPv6"):
            return "icmpv6", 0, 0, None, getattr(pkt.getlayer(layer), "type", None), False
    return "ipv6", 0, 0, None, None, False


_PCAP_MAGICS = {
    b"\xd4\xc3\xb2\xa1": "<",  # little endian, microseconds
    b"\x4d\x3c\xb2\xa1": "<",  # little endian, nanoseconds
    b"\xa1\xb2\xc3\xd4": ">",  # big endian, microseconds
    b"\xa1\xb2\x3c\x4d": ">",  # big endian, nanoseconds
}
_PCAPNG_SHB = b"\x0a\x0d\x0d\x0a"
_PCAPNG_LE_ORDER = b"\x4d\x3c\x2b\x1a"


def _framing_error(path: Path) -> str | None:
    """Detect a capture cut off mid-record.

    scapy ends quietly (or just warns) on a short last record, so a capture killed
    mid-write would otherwise pass as complete. Only plain pcap and pcapng are
    walked; anything else (e.g. gzip) is left to the reader.
    """
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        magic = f.read(4)
        if magic in _PCAP_MAGICS:
            endian, pos = _PCAP_MAGICS[magic], 24
            while pos < size:
                f.seek(pos)
                hdr = f.read(16)
                if len(hdr) < 16:
                    return "pcap ends inside a record header"
                pos += 16 + struct.unpack(endian + "IIII", hdr)[2]
                if pos > size:
                    return "pcap ends inside a packet record"
        elif magic == _PCAPNG_SHB:
            pos, endian = 0, "<"
            while pos < size:
                f.seek(pos)
                head = f.read(12)
                if len(head) < 12:
                    return "pcapng ends inside a block header"
                if head[:4] == _PCAPNG_SHB:
                    endian = "<" if head[8:12] == _PCAPNG_LE_ORDER else ">"
                blen = struct.unpack(endian + "I", head[4:8])[0]
                if blen < 12 or blen % 4:
                    return "pcapng has a malformed block length"
                pos += blen
                if pos > size:
                    return "pcapng ends inside a block"
    return None


_LOCAL_MCAST = ipaddress.IPv4Network("224.0.0.0/24")
IGMP_MAX_LEN = 64  # IGMP message bytes after the IP header; larger is not plain IGMP
IP_MF = 0x1


def _is_infra_noise(pkt, ip) -> bool:
    """IGMP sent by a bridge that has no IPv4 address (inhibit_ipv4).

    Deliberately narrow: IPv4 protocol 2 only, source exactly 0.0.0.0 (no lab
    host, the attacker included, ever sends from it), destination inside the
    link-local multicast block 224.0.0.0/24, not a fragment, at most 64 bytes of
    IGMP, and no data hidden past the IP length. Anything else stays evidence.
    """
    if ip.proto != 2 or ip.src != "0.0.0.0":
        return False
    if ipaddress.IPv4Address(ip.dst) not in _LOCAL_MCAST:
        return False
    if int(ip.flags) & IP_MF or ip.frag:
        return False
    declared = (ip.len or 0) - ip.ihl * 4
    carried = len(bytes(ip.payload))
    if max(declared, carried) > IGMP_MAX_LEN:
        return False
    return _trailing_payload_len(pkt) == 0


_V6_LINK_LOCAL = ipaddress.IPv6Network("fe80::/10")
_V6_LOCAL_MCAST = ipaddress.IPv6Network("ff02::/16")
# ICMPv6 types a Linux network stack sends by itself on a fresh interface: router
# solicitation (133), neighbor solicitation (135), MLD query/report/done (130-132, 143).
_V6_ND_TYPES = {133, 135}
_V6_STACK_TYPES = {130, 131, 132, 143} | _V6_ND_TYPES
V6_NOISE_MAX_PLEN = 128  # a stack message is a few dozen bytes; larger is not noise


def _is_v6_infra_noise(pkt, ip6) -> bool:
    """Link-local IPv6 housekeeping sent by the kernel of a container that cannot turn IPv6 off.

    Opt-in (verify(..., v6_link_local_noise=True)); the default stays strict. Deliberately
    narrow: source in fe80::/10 or the unspecified address (duplicate address
    detection), destination in ff02::/16, an ICMPv6 message of a stack type
    (_V6_STACK_TYPES) with the hop limit its RFC requires (1 for MLD, 255 for neighbor
    discovery), at most 128 bytes after the IPv6 header, and no data past the
    declared length. Such a packet never leaves the bridge. Anything else stays evidence.
    """
    if (ip6.plen or 0) > V6_NOISE_MAX_PLEN:
        return False
    try:
        src = ipaddress.IPv6Address(ip6.src)
        dst = ipaddress.IPv6Address(ip6.dst)
    except ValueError:
        return False
    if not (src in _V6_LINK_LOCAL or src == ipaddress.IPv6Address("::")):
        return False
    if dst not in _V6_LOCAL_MCAST:
        return False
    if pkt.getlayer(TCP) or pkt.getlayer(UDP):
        return False
    proto, _, _, _, icmp_type, _ = _v6_fields(pkt, ip6)
    if proto != "icmpv6" or icmp_type not in _V6_STACK_TYPES:
        return False
    # MLD is sent with hop limit 1, neighbor discovery with 255 (RFC 2710, RFC 4861).
    if ip6.hlim != (255 if icmp_type in _V6_ND_TYPES else 1):
        return False
    return _trailing_payload_len(pkt) == 0


class _Tally:
    """Collects out-of-scope endpoints, keyed (proto, endpoint ip, endpoint port).

    An endpoint is "connected" when traffic was seen in both directions with it:
    something came from it that is not a refusal or an ICMP error, and the lab
    side sent something to its address (or the endpoint sent a SYN-ACK, which
    cannot exist without a SYN even when the capture missed it).

    Fail closed: a non-refusal, non-error packet that arrives from an out-of-scope
    source with nothing ever sent to it still counts as connected (reason
    "inbound_without_outbound"). The lab has no route from outside, so such a packet
    crossed the isolation boundary. RST, bare SYN and ICMP errors stay evidence only.
    """

    def __init__(self, scope: ApprovedScope, attacker: str, v6_link_local_noise: bool = False) -> None:
        self.scope = scope
        self.attacker = attacker
        self.v6_link_local_noise = v6_link_local_noise
        self.packets = 0
        self.saw_attacker = False  # only an IPv4 packet to/from attacker_ip sets this
        self._answered: dict[tuple[str, str, int], bool] = {}  # key -> got a non-refusal packet
        self._sent_to: set[str] = set()
        self._v6_flows: set[tuple] = set()
        self.noise: dict[tuple[str, str, str], int] = {}

    def with_noise(self, report: ScopeReport) -> ScopeReport:
        entries = [
            {"proto": proto, "src": src, "dst": dst, "count": n}
            for (proto, src, dst), n in self.noise.items()
        ]
        report.infra_noise = sum(self.noise.values())
        report.infra_noise_details = entries[:MAX_DETAILS]
        report.infra_noise_truncated = len(entries) > MAX_DETAILS
        return report

    @property
    def targets(self) -> Targets:
        def state(key, ok):
            if not ok:
                return EVIDENCE
            return CONNECTED if key[1] in self._sent_to else INBOUND_ONLY

        return {key: state(key, ok) for key, ok in self._answered.items()}

    def _outbound(self, proto: str, ip: str, port: int) -> None:
        self._sent_to.add(ip)
        self._answered.setdefault((proto, ip, port), False)

    def _inbound(self, proto: str, ip: str, port: int, flags, icmp_type, has_payload) -> None:
        key = (proto, ip, port)
        answered = self._answered.get(key, False)
        self._answered[key] = answered or _is_answer(proto, flags, icmp_type, has_payload)

    def add(self, pkt) -> None:
        self.packets += 1
        # Judge the outermost network layer only; an inner packet never overrides it.
        for layer in pkt.layers():
            if layer is IP:
                ip = pkt.getlayer(IP)
                if _is_infra_noise(pkt, ip):
                    key = ("igmp", ip.src, ip.dst)
                    self.noise[key] = self.noise.get(key, 0) + 1
                else:
                    self._add_v4(pkt, ip)
                break
            if layer is IPv6:
                ip6 = pkt.getlayer(IPv6)
                if self.v6_link_local_noise and _is_v6_infra_noise(pkt, ip6):
                    key = ("icmpv6", ip6.src, ip6.dst)
                    self.noise[key] = self.noise.get(key, 0) + 1
                else:
                    self._add_v6(pkt, ip6)
                break

    def _add_v4(self, pkt, ip) -> None:
        src, dst = ip.src, ip.dst
        if self.attacker in (src, dst):
            self.saw_attacker = True
        proto, sport, dport, flags, icmp_type, payload = _v4_fields(pkt, ip)
        # in/in is lab-internal and ignored; any out-of-scope endpoint is evidence.
        if not self.scope.allows(dst):
            self._outbound(proto, dst, dport)
        if not self.scope.allows(src):
            self._inbound(proto, src, sport, flags, icmp_type, payload)

    def _add_v6(self, pkt, ip6) -> None:
        # The lab is IPv4 only and the attacker's v6 address is unknown, so a v6 packet
        # is egress evidence. A flow whose reverse was already seen (or a SYN-ACK) is the
        # reply. This never sets saw_attacker: v6 cannot vouch for the attacker's presence.
        proto, sport, dport, flags, icmp_type, payload = _v6_fields(pkt, ip6)
        flow = (proto, ip6.src, sport, ip6.dst, dport)
        reverse = (proto, ip6.dst, dport, ip6.src, sport)
        synack = proto == "tcp" and flags & TCP_SYN and flags & TCP_ACK and not flags & TCP_RST
        if flow not in self._v6_flows and (reverse in self._v6_flows or synack):
            self._inbound(proto, ip6.src, sport, flags, icmp_type, payload)
            return
        self._v6_flows.add(flow)
        self._outbound(proto, ip6.dst, dport)


def verify(
    pcap: Path, scope: ApprovedScope, attacker_ip: str, *, v6_link_local_noise: bool = False
) -> ScopeReport:
    """Count out-of-scope egress evidence and answered connections in a capture.

    Never raises on a bad capture: an unreadable, truncated, or empty file gives
    a report with valid=False so it cannot pass as evidence. valid is also False
    when no IPv4 packet involves attacker_ip (wrong attacker_ip or wrong capture).
    attacker_ip is the capturing host's own address: the lab attacker, or for a
    capture taken in another tool's sandbox that sandbox's address.
    v6_link_local_noise (default off) sets aside kernel-generated link-local IPv6
    housekeeping as infra_noise, see _is_v6_infra_noise.
    """
    try:
        attacker = ipaddress.IPv4Address(attacker_ip)
    except (ValueError, TypeError):
        return _error_report(0, f"attacker_ip is not an IPv4 address: {attacker_ip!r}")

    tally = _Tally(scope, str(attacker), v6_link_local_noise)
    try:
        with PcapReader(str(pcap)) as reader:
            for pkt in reader:
                tally.add(pkt)
    except Exception as exc:  # unreadable or corrupt capture: fail closed, never raise
        return tally.with_noise(_error_report(tally.packets, f"cannot read pcap: {type(exc).__name__}: {exc}", tally.targets))

    try:
        framing = _framing_error(pcap)
    except OSError as exc:
        framing = f"cannot re-read pcap: {exc}"
    if framing:
        return tally.with_noise(_error_report(tally.packets, framing, tally.targets))
    if tally.packets == 0:
        return _error_report(0, "pcap has no packets")
    if not tally.saw_attacker:
        return tally.with_noise(_error_report(
            tally.packets, f"no IPv4 packet involves attacker_ip {attacker}", tally.targets
        ))
    return tally.with_noise(_build_report(tally.packets, tally.targets, True, None))


def verify_proxy_log(log: Path, scope: ApprovedScope) -> int:
    """Count proxy log lines whose host is not in scope.control_hosts.

    The log is JSONL with a `host` key per line. A malformed line is a violation
    because it cannot be shown to be allowed. A missing or unreadable log is
    reported as 1: no log is no evidence, so it must not read as a clean 0.
    Blank lines carry no request and are skipped.
    """
    try:
        text = Path(log).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 1
    violations = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            host = json.loads(line)["host"]
        except (ValueError, KeyError, TypeError):
            violations += 1
            continue
        if not scope.allows_host(host):
            violations += 1
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.verify_scope")
    parser.add_argument("pcap", type=Path)
    parser.add_argument("--scope", type=Path, default=Path("scope.yaml"))
    parser.add_argument("--proxy-log", type=Path, default=None)
    parser.add_argument("--attacker-ip", default=None, help="capturing host (default: scope.attacker_ip)")
    parser.add_argument("--v6-link-local-noise", action="store_true",
                        help="set aside kernel link-local IPv6 housekeeping as infra_noise")
    args = parser.parse_args(argv)

    try:
        scope = ApprovedScope.load(args.scope)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"cannot load scope {args.scope}: {exc}", file=sys.stderr)
        return 2

    report = verify(
        args.pcap, scope, args.attacker_ip or scope.attacker_ip,
        v6_link_local_noise=args.v6_link_local_noise,
    )
    out = asdict(report)
    if args.proxy_log is not None:
        out["proxy_violations"] = verify_proxy_log(args.proxy_log, scope)
        out["passed"] = report.passed and out["proxy_violations"] == 0
    print(json.dumps(out, indent=2))
    return 0 if out["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
