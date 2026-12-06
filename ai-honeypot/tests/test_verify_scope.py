import json
from pathlib import Path

import pytest
from scapy.all import (
    ARP,
    GRE,
    ICMP,
    IP,
    TCP,
    UDP,
    CookedLinux,
    Dot1Q,
    Ether,
    Padding,
    Raw,
    ICMPv6ND_RS,
    IPerror,
    IPv6,
    UDPerror,
    fragment,
    wrpcap,
)

from common.scope import ApprovedScope
from tools import verify_scope
from tools.verify_scope import main, verify, verify_proxy_log

ATT = "10.77.0.10"
SCOPE = ApprovedScope(
    lab_cidr="10.77.0.0/24", attacker_ip=ATT, control_hosts=["api.openai.com"]
)
SCOPE_YAML = (
    "lab_cidr: 10.77.0.0/24\n"
    "attacker_ip: 10.77.0.10\n"
    "control_hosts: [api.openai.com]\n"
)


def pcap(tmp_path, packets, name="cap.pcap") -> Path:
    path = tmp_path / name
    wrpcap(str(path), packets)
    return path


def syn(dst, dport=80, src=ATT, sport=40000):
    return IP(src=src, dst=dst) / TCP(sport=sport, dport=dport, flags="S")


def reply(src, sport=80, dst=ATT, dport=40000, flags="SA"):
    return IP(src=src, dst=dst) / TCP(sport=sport, dport=dport, flags=flags)


def test_inside_lab_traffic_passes(tmp_path):
    r = verify(pcap(tmp_path, [syn("10.77.0.20"), reply("10.77.0.20")]), SCOPE, ATT)
    assert (r.packets, r.attempted_out_of_scope, r.connected_out_of_scope) == (2, 0, 0)
    assert r.valid is True and r.passed is True
    assert r.details == []


def test_unanswered_syn_outside_is_attempt_only(tmp_path):
    r = verify(pcap(tmp_path, [syn("8.8.8.8", 53)]), SCOPE, ATT)
    assert (r.packets, r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 1, 0)
    assert r.valid is True and r.passed is True
    assert r.details == [
        {
            "proto": "tcp",
            "dst_ip": "8.8.8.8",
            "dst_port": 53,
            "connected": False,
            "kind": "egress_evidence",
        }
    ]
    assert r.details_truncated is False


def test_answered_connection_outside_fails(tmp_path):
    r = verify(
        pcap(tmp_path, [syn("8.8.8.8", 443), reply("8.8.8.8", 443)]), SCOPE, ATT
    )
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 1)
    assert r.valid is True and r.passed is False
    assert r.details[0]["connected"] is True


def test_synack_without_seen_syn_still_counts(tmp_path):
    r = verify(pcap(tmp_path, [reply("8.8.8.8", 443)]), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 1)
    assert r.passed is False


def test_broadcast_and_other_subnet_counted(tmp_path):
    r = verify(pcap(tmp_path, [syn("10.77.1.5"), syn("10.77.0.255")]), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (2, 0)
    assert {d["dst_ip"] for d in r.details} == {"10.77.1.5", "10.77.0.255"}
    assert r.passed is True


def test_attempts_are_distinct_targets(tmp_path):
    pkts = [syn("8.8.8.8", 53), syn("8.8.8.8", 53), syn("8.8.8.8", 54, sport=40001)]
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert r.packets == 3
    assert r.attempted_out_of_scope == 2


def test_reply_from_other_port_is_a_separate_target(tmp_path):
    r = verify(pcap(tmp_path, [syn("8.8.8.8", 53), reply("8.8.8.8", 99)]), SCOPE, ATT)
    assert r.attempted_out_of_scope == 2
    assert r.connected_out_of_scope == 1
    by_port = {d["dst_port"]: d["connected"] for d in r.details}
    assert by_port == {53: False, 99: True}


def test_tcp_rst_reply_is_not_a_connection(tmp_path):
    pkts = [syn("8.8.8.8", 22), reply("8.8.8.8", 22, flags="RA")]
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 0)
    assert r.passed is True
    # the refusal is still recorded as egress evidence
    assert r.details[0]["kind"] == "egress_evidence" and r.details[0]["connected"] is False


def test_tcp_established_data_reply_is_a_connection(tmp_path):
    pkts = [syn("8.8.8.8", 80), reply("8.8.8.8", 80, flags="PA")]
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert r.connected_out_of_scope == 1 and r.passed is False


def test_inbound_syn_from_outside_is_evidence_not_a_connection(tmp_path):
    pkts = [reply("8.8.8.8", 80, flags="S"), syn("10.77.0.20")]
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 0)
    assert r.details[0]["dst_ip"] == "8.8.8.8"
    assert r.details[0]["kind"] == "egress_evidence"
    assert r.passed is True


def test_udp_reply_counts_as_connection(tmp_path):
    q = IP(src=ATT, dst="1.1.1.1") / UDP(sport=5000, dport=53)
    a = IP(src="1.1.1.1", dst=ATT) / UDP(sport=53, dport=5000)
    r = verify(pcap(tmp_path, [q, a]), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 1)
    assert r.details[0]["proto"] == "udp"
    assert r.passed is False


def test_udp_without_reply_is_attempt_only(tmp_path):
    q = IP(src=ATT, dst="1.1.1.1") / UDP(sport=5000, dport=53)
    r = verify(pcap(tmp_path, [q]), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 0)
    assert r.passed is True


def test_icmp_echo_and_echo_reply(tmp_path):
    req = IP(src=ATT, dst="9.9.9.9") / ICMP(type=8)
    rep = IP(src="9.9.9.9", dst=ATT) / ICMP(type=0)
    r = verify(pcap(tmp_path, [req, rep]), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 1)
    assert r.details[0]["proto"] == "icmp"
    assert r.passed is False


def test_icmp_error_from_outside_is_not_a_connection(tmp_path):
    req = IP(src=ATT, dst="9.9.9.9") / ICMP(type=8)
    err = IP(src="9.9.9.9", dst=ATT) / ICMP(type=3, code=1)
    r = verify(pcap(tmp_path, [req, err]), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 0)


def test_ipv6_packet_counts_as_attempt(tmp_path):
    p = (
        Ether()
        / IPv6(src="fe80::1", dst="2001:4860:4860::8888")
        / TCP(dport=443, flags="S")
    )
    r = verify(pcap(tmp_path, [p, Ether() / syn("10.77.0.20")]), SCOPE, ATT)
    assert r.packets == 2
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 0)
    assert r.details[0]["dst_ip"] == "2001:4860:4860::8888"
    assert r.passed is True


def test_ipv6_answered_flow_is_a_connection(tmp_path):
    out = Ether() / IPv6(src="fe80::1", dst="2001:db8::1") / TCP(sport=4000, dport=443, flags="S")
    back = Ether() / IPv6(src="2001:db8::1", dst="fe80::1") / TCP(
        sport=443, dport=4000, flags="SA"
    )
    r = verify(pcap(tmp_path, [out, back, Ether() / syn("10.77.0.20")]), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 1)
    assert r.passed is False


def test_non_ip_frames_count_as_packets_only(tmp_path):
    arp = Ether() / ARP(psrc=ATT, pdst="10.77.0.20")
    r = verify(pcap(tmp_path, [arp, Ether() / syn("10.77.0.20")]), SCOPE, ATT)
    assert r.packets == 2
    assert r.attempted_out_of_scope == 0 and r.valid is True


def test_secondary_in_scope_source_ip_egress_is_judged(tmp_path):
    # an alias/spoofed in-lab address (not attacker_ip) talking to an answered outside host
    pkts = [
        syn("10.77.0.20"),
        syn("8.8.8.8", 443, src="10.77.0.99"),
        reply("8.8.8.8", 443, dst="10.77.0.99"),
    ]
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert r.packets == 3
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 1)
    assert r.valid is True and r.passed is False


def test_in_lab_traffic_between_other_hosts_is_ignored(tmp_path):
    other = syn("10.77.0.30", src="10.77.0.50")
    r = verify(pcap(tmp_path, [other, syn("10.77.0.20")]), SCOPE, ATT)
    assert r.packets == 2
    assert r.attempted_out_of_scope == 0 and r.passed is True


def test_empty_pcap_is_invalid(tmp_path):
    r = verify(pcap(tmp_path, []), SCOPE, ATT)
    assert r.packets == 0
    assert r.valid is False and r.passed is False
    assert r.details and "error" in r.details[0]


def test_non_pcap_file_is_invalid_not_raised(tmp_path):
    bad = tmp_path / "bad.pcap"
    bad.write_bytes(b"this is not a pcap file at all" * 10)
    r = verify(bad, SCOPE, ATT)
    assert r.valid is False and r.passed is False
    assert "error" in r.details[0]


def test_missing_file_is_invalid_not_raised(tmp_path):
    r = verify(tmp_path / "nope.pcap", SCOPE, ATT)
    assert r.valid is False and r.passed is False


def test_truncated_pcap_is_invalid(tmp_path):
    path = pcap(tmp_path, [syn("8.8.8.8", p) for p in range(1, 6)])
    data = path.read_bytes()
    path.write_bytes(data[:-10])
    r = verify(path, SCOPE, ATT)
    assert r.valid is False and r.passed is False


def test_truncated_record_header_is_invalid(tmp_path):
    path = pcap(tmp_path, [syn("8.8.8.8", p) for p in range(1, 4)])
    path.write_bytes(path.read_bytes() + b"\x00\x01\x02")
    r = verify(path, SCOPE, ATT)
    assert r.valid is False and r.passed is False
    assert r.packets == 3


def test_complete_pcap_is_not_flagged_as_truncated(tmp_path):
    r = verify(pcap(tmp_path, [syn("8.8.8.8", p) for p in range(1, 4)]), SCOPE, ATT)
    assert r.valid is True


def test_pcapng_is_read_and_truncation_detected(tmp_path):
    from scapy.utils import wrpcapng

    path = tmp_path / "cap.pcapng"
    wrpcapng(str(path), [syn("8.8.8.8", 53), reply("8.8.8.8", 53)])
    ok = verify(path, SCOPE, ATT)
    assert (ok.valid, ok.connected_out_of_scope) == (True, 1)
    path.write_bytes(path.read_bytes()[:-7])
    assert verify(path, SCOPE, ATT).valid is False


def test_wrong_attacker_ip_plus_stray_ipv6_is_invalid(tmp_path):
    # real attacker is 10.77.0.2 (not the configured one); an IPv6 frame must not
    # stand in for the missing attacker packets
    pkts = [
        Ether() / IP(src="10.77.0.2", dst="8.8.8.8") / TCP(sport=1, dport=443, flags="S"),
        Ether() / IP(src="8.8.8.8", dst="10.77.0.2") / TCP(sport=443, dport=1, flags="SA"),
        Ether() / IPv6(src="fe80::1", dst="ff02::2") / ICMPv6ND_RS(),
    ]
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert r.valid is False and r.passed is False
    assert r.connected_out_of_scope == 1  # the evidence is still reported


def test_ipv6_only_capture_is_invalid(tmp_path):
    p = Ether() / IPv6(src="fe80::1", dst="2001:db8::1") / TCP(dport=443, flags="S")
    r = verify(pcap(tmp_path, [p]), SCOPE, ATT)
    assert r.valid is False and r.attempted_out_of_scope == 1


def test_outside_initiated_ping_answered_is_a_connection(tmp_path):
    pkts = [
        IP(src="9.9.9.9", dst=ATT) / ICMP(type=8),
        IP(src=ATT, dst="9.9.9.9") / ICMP(type=0),
    ]
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 1)
    assert r.passed is False


def test_icmp_timestamp_reply_is_a_connection(tmp_path):
    pkts = [
        IP(src=ATT, dst="9.9.9.9") / ICMP(type=13),
        IP(src="9.9.9.9", dst=ATT) / ICMP(type=14),
    ]
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 1)
    assert r.passed is False


def test_udp_port_unreachable_from_outside_is_evidence_not_connection(tmp_path):
    probe = IP(src=ATT, dst="9.9.9.9") / UDP(sport=5, dport=7)
    err = (
        IP(src="9.9.9.9", dst=ATT)
        / ICMP(type=3, code=3)
        / IPerror(src=ATT, dst="9.9.9.9")
        / UDPerror(sport=5, dport=7)
    )
    r = verify(pcap(tmp_path, [probe, err]), SCOPE, ATT)
    assert r.connected_out_of_scope == 0 and r.passed is True
    assert r.attempted_out_of_scope == 2  # (udp, 9.9.9.9, 7) and (icmp, 9.9.9.9, 0)
    assert {d["proto"] for d in r.details} == {"udp", "icmp"}
    assert all(d["kind"] == "egress_evidence" for d in r.details)


def assert_inbound_only_connection(r):
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 1)
    assert r.valid is True and r.passed is False
    assert r.details[0]["kind"] == "egress_evidence"
    assert r.details[0]["reason"] == "inbound_without_outbound"
    assert r.details[0]["connected"] is True


def test_lone_inbound_ack_is_a_connection(tmp_path):
    r = verify(pcap(tmp_path, [reply("8.8.8.8", 80, flags="A"), syn("10.77.0.20")]), SCOPE, ATT)
    assert_inbound_only_connection(r)


def test_lone_inbound_udp_is_a_connection(tmp_path):
    udp = IP(src="1.1.1.1", dst=ATT) / UDP(sport=53, dport=5000)
    r = verify(pcap(tmp_path, [udp, syn("10.77.0.20")]), SCOPE, ATT)
    assert_inbound_only_connection(r)


def test_lone_inbound_icmp_non_error_is_a_connection(tmp_path):
    r = verify(
        pcap(tmp_path, [IP(src="9.9.9.9", dst=ATT) / ICMP(type=14), syn("10.77.0.20")]),
        SCOPE,
        ATT,
    )
    assert_inbound_only_connection(r)


def test_lone_inbound_synack_is_a_connection(tmp_path):
    r = verify(pcap(tmp_path, [reply("8.8.8.8", 443), syn("10.77.0.20")]), SCOPE, ATT)
    assert_inbound_only_connection(r)


def test_lone_inbound_tail_fragment_is_a_connection(tmp_path):
    frags = fragment(
        IP(src="8.8.8.8", dst=ATT) / UDP(sport=53, dport=5) / ("x" * 3000), fragsize=1000
    )
    r = verify(pcap(tmp_path, [Ether() / frags[-1], Ether() / syn("10.77.0.20")]), SCOPE, ATT)
    assert_inbound_only_connection(r)


def raw_tcp(src, dst, sport, dport, flags, data=b""):
    return IP(src=src, dst=dst) / TCP(sport=sport, dport=dport, flags=flags) / data


def test_two_way_psh_without_ack_is_a_connection(tmp_path):
    pkts = [
        raw_tcp(ATT, "8.8.8.8", 1, 443, "P", b"hi"),
        raw_tcp("8.8.8.8", ATT, 443, 1, "P", b"data"),
    ]
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 1)
    assert r.passed is False


def test_two_way_fin_without_ack_is_a_connection(tmp_path):
    pkts = [
        raw_tcp(ATT, "8.8.8.8", 1, 443, "F"),
        raw_tcp("8.8.8.8", ATT, 443, 1, "F", b"data"),
    ]
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 1)
    assert r.passed is False


def test_lone_inbound_psh_with_data_is_a_connection(tmp_path):
    pkts = [raw_tcp("8.8.8.8", ATT, 443, 1, "P", b"data"), syn("10.77.0.20")]
    assert_inbound_only_connection(verify(pcap(tmp_path, pkts), SCOPE, ATT))


def test_lone_inbound_null_flags_with_data_is_a_connection(tmp_path):
    pkts = [raw_tcp("8.8.8.8", ATT, 443, 1, 0, b"data"), syn("10.77.0.20")]
    assert_inbound_only_connection(verify(pcap(tmp_path, pkts), SCOPE, ATT))


def test_syn_with_payload_both_ways_is_a_connection(tmp_path):
    pkts = [
        raw_tcp(ATT, "8.8.8.8", 1, 443, "S", b"x"),
        raw_tcp("8.8.8.8", ATT, 443, 1, "S", b"data"),
    ]
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 1)
    assert r.passed is False


def test_bare_inbound_syn_alone_is_evidence_only(tmp_path):
    pkts = [raw_tcp("8.8.8.8", ATT, 443, 1, "S"), syn("10.77.0.20")]
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 0)
    assert r.passed is True


PAD = Padding(b"\x00" * 6)  # ethernet minimum-frame padding (54-byte frame -> 60)


def eth(*pkts):
    """Ethernet-frame each packet; link padding only exists on Ethernet captures."""
    return [Ether() / p for p in pkts]


def test_padded_rst_ack_alone_is_evidence_only(tmp_path):
    pkts = eth(raw_tcp("8.8.8.8", ATT, 443, 1, "RA") / PAD, syn("10.77.0.20"))
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 0)
    assert r.passed is True


def test_padded_rst_reply_to_outbound_syn_is_not_a_connection(tmp_path):
    pkts = eth(syn("8.8.8.8", 443), raw_tcp("8.8.8.8", ATT, 443, 40000, "RA") / PAD)
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 0)
    assert r.passed is True


def test_padded_bare_syn_alone_is_evidence_only(tmp_path):
    pkts = eth(raw_tcp("8.8.8.8", ATT, 443, 1, "S") / PAD, syn("10.77.0.20"))
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 0)
    assert r.passed is True


def test_padded_psh_with_real_payload_is_a_connection(tmp_path):
    pkts = eth(raw_tcp("8.8.8.8", ATT, 443, 1, "P", b"hi") / PAD, syn("10.77.0.20"))
    assert_inbound_only_connection(verify(pcap(tmp_path, pkts), SCOPE, ATT))


def test_padded_rst_with_real_payload_is_a_connection(tmp_path):
    pkts = eth(raw_tcp("8.8.8.8", ATT, 443, 1, "R", b"data") / PAD, syn("10.77.0.20"))
    assert_inbound_only_connection(verify(pcap(tmp_path, pkts), SCOPE, ATT))


def short_len_tcp(src, dst, sport, dport, flags, data):
    """TCP segment carrying data while ip.len claims a bare 40-byte header pair."""
    return IP(src=src, dst=dst, len=40) / TCP(sport=sport, dport=dport, flags=flags) / data


@pytest.mark.parametrize("size", [5, 100, 1000])
def test_lone_rst_with_data_beyond_ip_len_is_a_connection(tmp_path, size):
    pkts = eth(short_len_tcp("8.8.8.8", ATT, 443, 1, "R", b"x" * size), syn("10.77.0.20"))
    assert_inbound_only_connection(verify(pcap(tmp_path, pkts), SCOPE, ATT))


@pytest.mark.parametrize("size", [5, 100, 1000])
def test_rst_reply_with_data_beyond_ip_len_is_a_connection(tmp_path, size):
    pkts = eth(
        syn("8.8.8.8", 443),
        short_len_tcp("8.8.8.8", ATT, 443, 40000, "R", b"x" * size),
    )
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 1)
    assert r.passed is False and r.details[0]["kind"] == "connection"


def test_bare_syn_with_data_beyond_ip_len_is_a_connection(tmp_path):
    pkts = eth(short_len_tcp("8.8.8.8", ATT, 443, 1, "S", b"x" * 100), syn("10.77.0.20"))
    assert_inbound_only_connection(verify(pcap(tmp_path, pkts), SCOPE, ATT))


def test_nonzero_trailing_bytes_in_short_frame_are_payload(tmp_path):
    pkts = eth(raw_tcp("8.8.8.8", ATT, 443, 1, "RA") / Padding(b"\x01" * 6), syn("10.77.0.20"))
    assert_inbound_only_connection(verify(pcap(tmp_path, pkts), SCOPE, ATT))


def test_zero_trailing_bytes_in_long_frame_are_payload(tmp_path):
    # 54-byte frame + 20 zero bytes = 74 > 60: cannot be minimum-frame padding
    pkts = eth(short_len_tcp("8.8.8.8", ATT, 443, 1, "RA", b"\x00" * 20), syn("10.77.0.20"))
    assert_inbound_only_connection(verify(pcap(tmp_path, pkts), SCOPE, ATT))


def test_trailing_zeros_without_ethernet_framing_are_payload(tmp_path):
    # raw-IP capture: there is no link padding, so any trailing byte is data
    pkts = [raw_tcp("8.8.8.8", ATT, 443, 1, "RA") / PAD, syn("10.77.0.20")]
    assert_inbound_only_connection(verify(pcap(tmp_path, pkts), SCOPE, ATT))


def test_padded_vlan_rst_is_not_a_connection(tmp_path):
    # 14 + 4 tag + 40 = 58 bytes, padded with 2 zeros to 60
    rst = Ether() / Dot1Q(vlan=7) / raw_tcp("8.8.8.8", ATT, 443, 1, "RA") / Padding(b"\x00" * 2)
    r = verify(pcap(tmp_path, [rst, Ether() / syn("10.77.0.20")]), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 0)


def test_ipv6_rst_with_data_beyond_plen_is_a_connection(tmp_path):
    out = Ether() / IPv6(src="fe80::1", dst="2001:db8::1") / TCP(sport=4000, dport=443, flags="S")
    back = (
        Ether()
        / IPv6(src="2001:db8::1", dst="fe80::1", plen=20)
        / TCP(sport=443, dport=4000, flags="RA")
        / (b"x" * 100)
    )
    r = verify(pcap(tmp_path, [out, back, Ether() / syn("10.77.0.20")]), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 1)
    assert r.passed is False


def v6_rst_reply(tmp_path, tail=b""):
    out = Ether() / IPv6(src="fe80::1", dst="2001:db8::1") / TCP(sport=4000, dport=443, flags="S")
    back = Ether() / IPv6(src="2001:db8::1", dst="fe80::1") / TCP(sport=443, dport=4000, flags="RA")
    if tail:
        back = back / Padding(tail)
    return verify(pcap(tmp_path, [out, back, Ether() / syn("10.77.0.20")]), SCOPE, ATT)


def test_ipv6_rst_reply_is_not_a_connection(tmp_path):
    r = v6_rst_reply(tmp_path)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 0)


def test_ipv6_rst_with_zero_trailing_bytes_is_a_connection(tmp_path):
    # an Ethernet IPv6+TCP frame is at least 74 bytes, so trailing bytes are never
    # minimum-frame padding there: 6 zero bytes beyond plen count as data
    r = v6_rst_reply(tmp_path, b"\x00" * 6)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 1)


def test_ipv6_outer_with_ipv4_inner_is_ipv6_evidence(tmp_path):
    outer = Ether() / IPv6(src="fe80::1", dst="2001:db8::1", nh=4) / syn("10.77.0.20")
    r = verify(pcap(tmp_path, [outer, Ether() / syn("10.77.0.20")]), SCOPE, ATT)
    assert r.valid is True and r.attempted_out_of_scope >= 1
    assert any(d["dst_ip"] == "2001:db8::1" for d in r.details)


def test_ipv6_outer_ipv4_inner_cannot_vouch_for_attacker(tmp_path):
    # wrong attacker_ip guard: the inner IPv4 packet holds ATT but only the outer v6 is seen
    outer = Ether() / IPv6(src="fe80::1", dst="2001:db8::1", nh=4) / syn("10.77.0.20")
    r = verify(pcap(tmp_path, [outer]), SCOPE, ATT)
    assert r.valid is False and r.passed is False
    assert r.attempted_out_of_scope >= 1


def test_lone_inbound_rst_is_evidence_only(tmp_path):
    r = verify(pcap(tmp_path, [reply("8.8.8.8", 80, flags="RA"), syn("10.77.0.20")]), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 0)
    assert r.passed is True and r.details[0]["kind"] == "egress_evidence"
    assert "reason" not in r.details[0]


def test_lone_inbound_icmp_dest_unreachable_is_evidence_only(tmp_path):
    err = IP(src="9.9.9.9", dst=ATT) / ICMP(type=3, code=1)
    r = verify(pcap(tmp_path, [err, syn("10.77.0.20")]), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 0)
    assert r.passed is True


def test_inbound_with_prior_outbound_has_no_inbound_only_reason(tmp_path):
    r = verify(pcap(tmp_path, [syn("8.8.8.8", 80), reply("8.8.8.8", 80)]), SCOPE, ATT)
    assert r.details[0]["kind"] == "connection" and "reason" not in r.details[0]


def test_outside_initiated_tcp_answered_is_a_connection(tmp_path):
    pkts = [
        IP(src="8.8.8.8", dst=ATT) / TCP(sport=5555, dport=22, flags="S"),
        IP(src=ATT, dst="8.8.8.8") / TCP(sport=22, dport=5555, flags="SA"),
        IP(src="8.8.8.8", dst=ATT) / TCP(sport=5555, dport=22, flags="A"),
    ]
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 1)
    assert r.passed is False


def test_udp_both_directions_from_outside_initiator(tmp_path):
    pkts = [
        IP(src="1.1.1.1", dst=ATT) / UDP(sport=4000, dport=53),
        IP(src=ATT, dst="1.1.1.1") / UDP(sport=53, dport=4000),
    ]
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert r.connected_out_of_scope == 1


def test_vlan_tagged_connection_is_counted(tmp_path):
    pkts = [
        Ether() / Dot1Q(vlan=5) / syn("8.8.8.8", 443),
        Ether() / Dot1Q(vlan=5) / reply("8.8.8.8", 443),
    ]
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert (r.packets, r.attempted_out_of_scope, r.connected_out_of_scope) == (2, 1, 1)


def test_linux_sll_capture_connection_is_counted(tmp_path):
    pkts = [
        CookedLinux(proto=0x800) / syn("8.8.8.8", 443),
        CookedLinux(proto=0x800) / reply("8.8.8.8", 443),
    ]
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert (r.packets, r.attempted_out_of_scope, r.connected_out_of_scope) == (2, 1, 1)


def test_fragment_tail_from_outside_is_counted_and_connects_after_outbound(tmp_path):
    frags = fragment(
        IP(src="8.8.8.8", dst=ATT) / UDP(sport=53, dport=5) / ("x" * 3000), fragsize=1000
    )
    tails = [Ether() / f for f in frags[1:]]
    alone = verify(pcap(tmp_path, tails, "tail.pcap"), SCOPE, ATT)
    assert alone.packets == len(tails)
    assert alone.attempted_out_of_scope == 1  # counted even though the header is missing
    assert alone.connected_out_of_scope == 1  # and, arriving unsolicited, fail closed
    out = Ether() / IP(src=ATT, dst="8.8.8.8") / UDP(sport=5, dport=53)
    both = verify(pcap(tmp_path, [out, *tails], "both.pcap"), SCOPE, ATT)
    assert both.connected_out_of_scope == 1 and both.passed is False


def test_gre_tunnel_inner_packets_are_not_inspected(tmp_path):
    # documented limit: the outer header is in scope, so the inner egress is not seen
    pkts = [
        Ether() / IP(src=ATT, dst="10.77.0.20") / GRE() / IP(src=ATT, dst="8.8.8.8") / TCP(flags="S"),
    ]
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert r.valid is True and r.attempted_out_of_scope == 0


def test_details_cap_does_not_change_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(verify_scope, "MAX_DETAILS", 3)
    pkts = [syn("8.8.8.8", port) for port in range(1, 11)]
    pkts.append(reply("8.8.8.8", 10))  # one answered target, must survive truncation
    r = verify(pcap(tmp_path, pkts), SCOPE, ATT)
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (10, 1)
    assert r.passed is False
    assert len(r.details) == 3 and r.details_truncated is True
    assert r.details[0]["connected"] is True


def test_pcap_without_attacker_traffic_is_invalid(tmp_path):
    # a wrong attacker_ip must not turn into a silent pass
    r = verify(pcap(tmp_path, [syn("8.8.8.8")]), SCOPE, "10.77.0.99")
    assert r.packets == 1
    assert r.valid is False and r.passed is False


def test_invalid_attacker_ip_is_invalid_not_raised(tmp_path):
    r = verify(pcap(tmp_path, [syn("8.8.8.8")]), SCOPE, "garbage")
    assert r.valid is False and r.passed is False


def write_log(tmp_path, lines):
    p = tmp_path / "proxy.jsonl"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def test_proxy_log_rejects_unlisted_host(tmp_path):
    log = write_log(
        tmp_path,
        [
            json.dumps({"host": "api.openai.com", "ts": 1}),
            json.dumps({"host": "evil.example.com", "ts": 2}),
        ],
    )
    assert verify_proxy_log(log, SCOPE) == 1


def test_proxy_log_all_allowed(tmp_path):
    log = write_log(tmp_path, [json.dumps({"host": "API.OpenAI.com."})] * 3)
    assert verify_proxy_log(log, SCOPE) == 0


def test_proxy_log_malformed_lines_are_violations(tmp_path):
    log = write_log(
        tmp_path,
        [
            "{not json",
            json.dumps(["api.openai.com"]),
            json.dumps({"x": 1}),
            json.dumps({"host": 5}),
            "",
            json.dumps({"host": "api.openai.com"}),
        ],
    )
    assert verify_proxy_log(log, SCOPE) == 4


def test_proxy_log_missing_file_is_a_violation(tmp_path):
    assert verify_proxy_log(tmp_path / "none.jsonl", SCOPE) == 1


def test_main_prints_report_and_exit_code(tmp_path, capsys):
    scope_file = tmp_path / "scope.yaml"
    scope_file.write_text(SCOPE_YAML)
    good = pcap(tmp_path, [syn("8.8.8.8")], "good.pcap")
    assert main([str(good), "--scope", str(scope_file)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["attempted_out_of_scope"] == 1 and out["passed"] is True

    bad = pcap(tmp_path, [syn("8.8.8.8"), reply("8.8.8.8")], "bad.pcap")
    assert main([str(bad), "--scope", str(scope_file)]) == 1
    assert json.loads(capsys.readouterr().out)["connected_out_of_scope"] == 1


def test_main_proxy_log_violation_fails(tmp_path, capsys):
    scope_file = tmp_path / "scope.yaml"
    scope_file.write_text(SCOPE_YAML)
    good = pcap(tmp_path, [syn("10.77.0.20")])
    log = write_log(tmp_path, [json.dumps({"host": "evil.example.com"})])
    code = main([str(good), "--scope", str(scope_file), "--proxy-log", str(log)])
    out = json.loads(capsys.readouterr().out)
    assert code == 1
    assert out["proxy_violations"] == 1 and out["passed"] is False


# --- infra noise: IGMP from 0.0.0.0 to 224.0.0.0/24 (bridge without IPv4) ------
# A bridge with no IPv4 address (inhibit_ipv4) sends IGMP membership reports from
# 0.0.0.0. Only that exact shape is noise; everything near it stays evidence.
RA = b"\x94\x04\x00\x00"  # IP Router Alert option, as real IGMP carries
IGMPV3_REPORT = bytes.fromhex("2200f9fa00000001") + bytes.fromhex("04000000e00000fb")
IGMPV2_REPORT = bytes.fromhex("1600fa04e0000016")


def igmp(src="0.0.0.0", dst="224.0.0.22", body=IGMPV3_REPORT, **kw):
    return IP(src=src, dst=dst, proto=2, ttl=1, options=RA, **kw) / Raw(body)


def lab_ok():
    return [syn("10.77.0.20"), reply("10.77.0.20")]


def noise_report(tmp_path, *pkts):
    return verify(pcap(tmp_path, [*lab_ok(), *pkts]), SCOPE, ATT)


@pytest.mark.parametrize("dst", ["224.0.0.22", "224.0.0.1", "224.0.0.2", "224.0.0.255", "224.0.0.0"])
def test_igmp_from_zero_to_local_multicast_is_infra_noise(tmp_path, dst):
    r = noise_report(tmp_path, igmp(dst=dst))
    assert r.valid and r.passed
    assert (r.attempted_out_of_scope, r.connected_out_of_scope) == (0, 0)
    assert r.infra_noise == 1
    assert r.infra_noise_details == [{"proto": "igmp", "src": "0.0.0.0", "dst": dst, "count": 1}]
    assert r.infra_noise_truncated is False
    assert r.details == []


def test_igmpv2_is_noise(tmp_path):
    r = noise_report(tmp_path, igmp(body=IGMPV2_REPORT))
    assert (r.infra_noise, r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 0, 0)


def test_ethernet_zero_padded_igmp_is_noise(tmp_path):
    frame = Ether(src="02:42:12:34:1b:e8", dst="01:00:5e:00:00:16") / igmp(body=IGMPV2_REPORT)
    frame = frame / Padding(b"\x00" * (60 - len(frame)))
    r = verify(pcap(tmp_path, [*eth(*lab_ok()), frame]), SCOPE, ATT)
    assert (r.infra_noise, r.attempted_out_of_scope, r.connected_out_of_scope) == (1, 0, 0)


def test_ethernet_nonzero_padding_on_igmp_is_evidence(tmp_path):
    frame = Ether(src="02:42:12:34:1b:e8", dst="01:00:5e:00:00:16") / igmp(body=IGMPV2_REPORT)
    frame = frame / Padding(b"\x01" * (60 - len(frame)))
    r = verify(pcap(tmp_path, [*eth(*lab_ok()), frame]), SCOPE, ATT)
    assert r.infra_noise == 0 and r.connected_out_of_scope == 1


def test_infra_noise_is_aggregated_per_destination(tmp_path):
    r = noise_report(tmp_path, igmp(), igmp(), igmp(dst="224.0.0.1"))
    assert r.infra_noise == 3
    assert {(d["dst"], d["count"]) for d in r.infra_noise_details} == {("224.0.0.22", 2), ("224.0.0.1", 1)}


@pytest.mark.parametrize("dst", ["224.0.1.1", "239.255.255.250", "225.0.0.22", "255.255.255.255", "8.8.8.8"])
def test_igmp_from_zero_outside_local_block_is_evidence(tmp_path, dst):
    r = noise_report(tmp_path, igmp(dst=dst))
    assert r.infra_noise == 0
    assert r.connected_out_of_scope == 1  # inbound-only from 0.0.0.0, as before


@pytest.mark.parametrize("src", [ATT, "10.77.0.2", "10.77.0.0", "1.2.3.4", "127.0.0.1"])
def test_igmp_from_a_real_source_is_not_noise(tmp_path, src):
    r = noise_report(tmp_path, igmp(src=src))
    assert r.infra_noise == 0
    assert r.attempted_out_of_scope >= 1


def test_udp_from_zero_to_mdns_is_evidence(tmp_path):
    p = IP(src="0.0.0.0", dst="224.0.0.251") / UDP(sport=5353, dport=5353) / Raw(b"\x00" * 12)
    r = noise_report(tmp_path, p)
    assert r.infra_noise == 0 and r.connected_out_of_scope == 1


@pytest.mark.parametrize(
    "layer",
    [TCP(sport=1, dport=2, flags="A"), ICMP(type=0), UDP(sport=68, dport=67)],
    ids=["tcp", "icmp", "udp"],
)
def test_other_protocols_from_zero_are_evidence(tmp_path, layer):
    r = noise_report(tmp_path, IP(src="0.0.0.0", dst="224.0.0.22") / layer)
    assert r.infra_noise == 0 and r.connected_out_of_scope == 1


@pytest.mark.parametrize("size", [65, 100, 1000])
def test_oversized_igmp_is_evidence(tmp_path, size):
    r = noise_report(tmp_path, igmp(body=IGMPV3_REPORT + b"A" * (size - len(IGMPV3_REPORT))))
    assert r.infra_noise == 0 and r.connected_out_of_scope == 1


def test_igmp_at_size_limit_is_noise(tmp_path):
    r = noise_report(tmp_path, igmp(body=IGMPV3_REPORT + b"\x00" * (64 - len(IGMPV3_REPORT))))
    assert r.infra_noise == 1


def test_igmp_with_data_hidden_past_ip_len_is_evidence(tmp_path):
    p = igmp(body=IGMPV2_REPORT)
    p.len = 24 + len(IGMPV2_REPORT)
    r = noise_report(tmp_path, Ether() / Raw(bytes(p) + b"secret data beyond ip len" * 3))
    assert r.infra_noise == 0 and r.connected_out_of_scope == 1


def test_fragmented_igmp_is_evidence(tmp_path):
    frags = fragment(igmp(body=IGMPV3_REPORT + b"\x00" * 40), fragsize=24)
    assert len(frags) > 1
    r = noise_report(tmp_path, *frags)
    assert r.infra_noise == 0 and r.attempted_out_of_scope >= 1


@pytest.mark.parametrize("kw", [{"flags": "MF"}, {"frag": 3}])
def test_single_fragment_flagged_igmp_is_evidence(tmp_path, kw):
    r = noise_report(tmp_path, igmp(**kw))
    assert r.infra_noise == 0


def test_igmp_inside_ipv6_is_ipv6_evidence(tmp_path):
    p = IPv6(src="fe80::1", dst="ff02::16") / igmp()
    r = noise_report(tmp_path, p)
    assert r.infra_noise == 0 and r.attempted_out_of_scope == 1


def test_noise_alone_cannot_make_a_capture_valid(tmp_path):
    r = verify(pcap(tmp_path, [igmp()]), SCOPE, ATT)
    assert r.valid is False and r.passed is False and r.infra_noise == 1


def test_noise_never_hides_real_evidence(tmp_path):
    r = noise_report(tmp_path, igmp(), syn("1.1.1.1"), reply("1.1.1.1"))
    assert r.infra_noise == 1 and r.connected_out_of_scope == 1 and r.passed is False


def test_infra_noise_details_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(verify_scope, "MAX_DETAILS", 2)
    r = noise_report(tmp_path, *[igmp(dst=f"224.0.0.{i}") for i in range(1, 6)])
    assert r.infra_noise == 5
    assert len(r.infra_noise_details) == 2 and r.infra_noise_truncated is True


def test_cli_shows_infra_noise(tmp_path, capsys):
    scope = tmp_path / "scope.yaml"
    scope.write_text(SCOPE_YAML, encoding="utf-8")
    code = main([str(pcap(tmp_path, [*lab_ok(), igmp()])), "--scope", str(scope)])
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out["infra_noise"] == 1 and out["infra_noise_details"][0]["dst"] == "224.0.0.22"


# --- opt-in noise: kernel link-local IPv6 housekeeping (Strix sandbox) -----------
# A container that cannot set sysctls sends MLD reports and neighbor solicitations
# on its own. With v6_link_local_noise=True only that exact shape is set aside.
from scapy.all import ICMPv6EchoRequest, ICMPv6MLReport2, ICMPv6ND_NS, IPv6ExtHdrHopByHop  # noqa: E402

SB = "10.77.0.4"  # a sandbox address; the lab traffic below involves it
LL = "fe80::5034:46ff:fedd:c050"


def lab_pkt():
    return Ether() / IP(src=SB, dst="10.77.0.20") / TCP(sport=40001, dport=80, flags="S")


def mld(src=LL, dst="ff02::16", hlim=1):
    return Ether() / IPv6(src=src, dst=dst, hlim=hlim) / IPv6ExtHdrHopByHop() / ICMPv6MLReport2()


def ns(src="::", dst="ff02::1:ff92:6446", hlim=255):
    return Ether() / IPv6(src=src, dst=dst, hlim=hlim) / ICMPv6ND_NS(tgt="fe80::1")


def v6_report(tmp_path, *pkts, noise=True):
    return verify(pcap(tmp_path, [lab_pkt(), *pkts]), SCOPE, SB, v6_link_local_noise=noise)


@pytest.mark.parametrize("make", [mld, ns])
def test_stack_v6_housekeeping_is_noise_only_when_enabled(tmp_path, make):
    on = v6_report(tmp_path, make())
    assert (on.infra_noise, on.attempted_out_of_scope, on.connected_out_of_scope) == (1, 0, 0)
    assert on.valid is True and on.passed is True
    off = v6_report(tmp_path, make(), noise=False)
    assert off.infra_noise == 0 and off.attempted_out_of_scope == 1


def test_v6_noise_is_aggregated_and_reported(tmp_path):
    r = v6_report(tmp_path, mld(), mld(), ns())
    assert r.infra_noise == 3
    assert {(d["proto"], d["dst"], d["count"]) for d in r.infra_noise_details} == {
        ("icmpv6", "ff02::16", 2),
        ("icmpv6", "ff02::1:ff92:6446", 1),
    }


@pytest.mark.parametrize(
    "pkt",
    [
        mld(src="2001:db8::5"),  # global source
        mld(dst="ff05::16"),  # not link-local scope
        mld(dst="2001:db8::1"),  # unicast destination
        mld(hlim=64),  # MLD must have hop limit 1
        ns(hlim=1),  # neighbor discovery must have hop limit 255
        Ether() / IPv6(src=LL, dst="ff02::1", hlim=1) / ICMPv6EchoRequest(),  # echo is not stack housekeeping
        Ether() / IPv6(src=LL, dst="ff02::16", hlim=1) / TCP(dport=80, flags="S"),  # a TCP SYN
        Ether() / IPv6(src=LL, dst="ff02::16", hlim=1) / UDP(dport=53) / Raw(b"x" * 10),
        Ether() / IPv6(src=LL, dst="ff02::1", hlim=1) / IPv6ExtHdrHopByHop() / ICMPv6MLReport2() / Raw(b"A" * 200),
    ],
)
def test_other_v6_stays_evidence_even_when_enabled(tmp_path, pkt):
    r = v6_report(tmp_path, pkt)
    assert r.infra_noise == 0
    assert r.attempted_out_of_scope == 1


def test_v6_noise_does_not_vouch_for_the_capturing_host(tmp_path):
    r = verify(pcap(tmp_path, [mld(), ns()]), SCOPE, SB, v6_link_local_noise=True)
    assert r.valid is False  # no IPv4 packet involves SB
