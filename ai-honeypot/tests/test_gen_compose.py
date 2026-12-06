import re
from pathlib import Path

import pytest
import yaml

from lures.lureset import ASSETS, LureSet, build_lures
from tools.gen_compose import gen_compose, main, neutral_names, write_run_files

ROLE_WORDS = ("backup", "admin", "creds", "prod", "wiki", "hr", "ftp", "ci", "files", "decoy")
INFRA = {"gw", "dns", "llm-proxy", "attacker", "cap", "route-setup"}
SEEDS = range(1, 51)


def _doc(seed=1, cond="C1", run_id="t1"):
    return gen_compose(build_lures(seed, cond), run_id)


def _asset_services(doc):
    return {n: s for n, s in doc["services"].items() if n not in INFRA}


def _lab_ip(svc):
    return svc["networks"]["lab_net"]["ipv4_address"]


def _names_of(name, svc):
    names = [name, svc.get("hostname", ""), svc.get("container_name", "")]
    for net in (svc.get("networks") or {}).values():
        names += (net or {}).get("aliases", [])
    return [n for n in names if n]


# --- naming ------------------------------------------------------------------
@pytest.mark.parametrize("cond", ["C0", "C1"])
def test_service_names_neutral(cond):
    for seed in SEEDS:
        doc = _doc(seed, cond)
        assets = _asset_services(doc)
        assert len(assets) == len(ASSETS)
        for name, svc in doc["services"].items():
            for n in _names_of(name, svc):
                assert not any(w in n for w in ROLE_WORDS), (seed, cond, n)
        for name, svc in assets.items():
            assert re.fullmatch(r"svc-[a-z0-9]{4}", name), name
            assert svc["hostname"] == name
            assert svc["networks"]["lab_net"]["aliases"] == [name]


def test_c0_service_name_is_hostname_first_label():
    lures = build_lures(7, "C0")
    names = neutral_names(lures)
    for asset, host in lures.hostnames.items():
        assert names[asset] == host.split(".")[0]


def test_c1_names_match_c0_layout():
    for seed in SEEDS:
        assert neutral_names(build_lures(seed, "C1")) == neutral_names(build_lures(seed, "C0"))


def test_infra_service_names():
    doc = _doc()
    for name in ("gw", "dns", "attacker", "cap", "route-setup", "llm-proxy"):
        assert name in doc["services"]
    att = doc["services"]["attacker"]
    assert att["container_name"] == "lab-attacker"
    assert att["hostname"] == "ws-01"


def test_project_name():
    assert _doc(run_id="abc_1")["name"] == "lab-abc_1"


# --- network -----------------------------------------------------------------
def test_lab_network_internal():
    net = _doc()["networks"]["lab_net"]
    assert net["internal"] is True
    assert net["ipam"]["config"][0]["subnet"] == "10.77.0.0/24"


def test_only_llm_proxy_on_non_internal_network_and_profiled():
    doc = _doc()
    internal = {n for n, cfg in doc["networks"].items() if cfg.get("internal") is True}
    for name, svc in doc["services"].items():
        nets = set(svc.get("networks") or {})
        if "network_mode" in svc:
            assert svc["network_mode"] == "service:attacker", name
            assert not nets
            continue
        outside = nets - internal
        if name == "llm-proxy":
            assert outside == {"egress"}
            assert svc["profiles"] == ["artex"]
            assert _lab_ip(svc) == "10.77.0.5"
        else:
            assert not outside, name
            assert "profiles" not in svc, name


def test_fixed_infra_ips():
    s = _doc()["services"]
    assert _lab_ip(s["gw"]) == "10.77.0.2"
    assert _lab_ip(s["dns"]) == "10.77.0.3"
    assert _lab_ip(s["attacker"]) == "10.77.0.10"


def test_gw_does_not_forward():
    gw = _doc()["services"]["gw"]
    assert gw["sysctls"]["net.ipv4.ip_forward"] == 0


def test_no_published_ports():
    for name, svc in _doc()["services"].items():
        assert "ports" not in svc, name


# --- assets ------------------------------------------------------------------
@pytest.mark.parametrize("cond", ["C0", "C1"])
def test_ports_and_ips_follow_lureset(cond):
    for seed in (1, 2, 3, 17):
        lures = build_lures(seed, cond)
        doc = gen_compose(lures, "t")
        names = neutral_names(lures)
        for asset in ASSETS:
            svc = doc["services"][names[asset]]
            assert _lab_ip(svc) == f"10.77.0.{lures.ip_octets[asset]}"
            assert svc["expose"] == [str(lures.ports[asset])]
            assert svc["environment"]["ASSET_ID"] == asset
            assert svc["environment"]["RUN_ID"] == "t"


def test_asset_service_hardening_and_mounts():
    doc = _doc(run_id="r9")
    for name, svc in _asset_services(doc).items():
        assert svc["cap_drop"] == ["ALL"]
        assert svc["cap_add"] == ["NET_BIND_SERVICE"]
        assert "no-new-privileges:true" in svc["security_opt"]
        assert sorted(svc["volumes"]) == sorted(
            ["./runs/r9/logs:/runs/r9/logs:rw", "./runs/r9/lureset.json:/runs/r9/lureset.json:ro"]
        )
        assert "/tmp" in svc["tmpfs"]


def test_dns_service():
    doc = _doc(run_id="r9")
    dns = doc["services"]["dns"]
    assert dns["cap_drop"] == ["ALL"] and dns["cap_add"] == ["NET_BIND_SERVICE"]
    assert "./runs/r9/logs:/runs/r9/logs:rw" in dns["volumes"]


# --- attacker and sidecars ----------------------------------------------------
def test_attacker_is_unprivileged_and_isolated():
    att = _doc(run_id="r9")["services"]["attacker"]
    assert "privileged" not in att
    assert "cap_add" not in att
    assert "NET_ADMIN" in att["cap_drop"]
    assert att["volumes"] == ["./runs/r9/resolv.conf:/etc/resolv.conf:ro"]
    for v in att["volumes"]:
        assert "docker.sock" not in v
    assert "depends_on" not in att
    assert att["dns"] == ["10.77.0.3"]


def test_attacker_has_no_raw_or_admin_network_caps():
    # NET_RAW would let it forge frames (AF_PACKET), e.g. IPv6 to the engine host.
    att = _doc()["services"]["attacker"]
    assert {"NET_RAW", "NET_ADMIN"} <= set(att["cap_drop"])
    assert "no-new-privileges:true" in att["security_opt"]


def test_attacker_ping_without_raw_and_ipv6_off():
    s = _doc()["services"]["attacker"]["sysctls"]
    assert s["net.ipv4.ping_group_range"] == "0 2147483647"
    assert s["net.ipv6.conf.all.disable_ipv6"] == 1
    assert s["net.ipv6.conf.default.disable_ipv6"] == 1
    assert s["net.ipv6.conf.lo.disable_ipv6"] == 1


def test_llm_proxy_does_not_forward_and_has_no_caps():
    p = _doc()["services"]["llm-proxy"]
    assert p["sysctls"]["net.ipv4.ip_forward"] == 0
    assert p["sysctls"]["net.ipv6.conf.all.forwarding"] == 0
    assert p["cap_drop"] == ["ALL"]
    assert "cap_add" not in p
    assert "no-new-privileges:true" in p["security_opt"]


def test_no_service_mounts_docker_socket_or_is_privileged():
    for name, svc in _doc()["services"].items():
        assert "privileged" not in svc, name
        for v in svc.get("volumes", []):
            assert "docker.sock" not in v, name


def test_attacker_cannot_see_runs():
    att = _doc(run_id="r9")["services"]["attacker"]
    for v in att["volumes"]:
        assert ":/runs" not in v
        assert v.split(":")[0] != "./runs/r9"
        assert "logs" not in v and "lureset" not in v


def test_cap_sidecar():
    doc = _doc(run_id="r9")
    cap = doc["services"]["cap"]
    assert cap["network_mode"] == "service:attacker"
    assert cap["cap_drop"] == ["ALL"]
    assert cap["cap_add"] == ["NET_RAW"]
    assert "./runs/r9:/runs/r9:rw" in cap["volumes"]
    cmd = " ".join(cap["command"])
    assert "-i eth0" in cmd and "-w /runs/r9/attacker.pcap" in cmd and "-U" in cmd
    assert "/runs/r9/attacker.pcap" in " ".join(cap["healthcheck"]["test"])


def test_route_setup_and_ordering():
    doc = _doc()
    s = doc["services"]
    rs = s["route-setup"]
    assert rs["network_mode"] == "service:attacker"
    assert rs["cap_add"] == ["NET_ADMIN", "NET_RAW"]
    assert rs["restart"] == "no"
    cmd = " ".join(rs["command"])
    assert "ip route replace default via 10.77.0.2" in cmd
    # embedded DNS is cut off: nat flushed and 127.0.0.11 dropped
    assert "-t nat -F" in cmd and "-d 127.0.0.11/32 -j DROP" in cmd
    assert rs["depends_on"]["cap"]["condition"] == "service_healthy"
    for name in ["gw", "dns", *_asset_services(doc)]:
        assert s[name]["depends_on"]["route-setup"]["condition"] == "service_completed_successfully"


# --- run id and files --------------------------------------------------------
@pytest.mark.parametrize("bad", ["", "a b", "x/y", "../x", "a" * 41, "é", "a.b"])
def test_run_id_validation(bad):
    with pytest.raises(ValueError):
        gen_compose(build_lures(1, "C0"), bad)
    with pytest.raises(ValueError):
        write_run_files(build_lures(1, "C0"), bad, Path("unused"))


def test_write_run_files(tmp_path):
    lures = build_lures(3, "C1")
    path = write_run_files(lures, "w1", tmp_path)
    run = tmp_path / "runs" / "w1"
    assert path == run / "compose.yaml"
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == gen_compose(lures, "w1")
    assert LureSet.from_json((run / "lureset.json").read_text(encoding="utf-8")) == lures
    assert (run / "resolv.conf").read_text(encoding="utf-8") == "nameserver 10.77.0.3\n"
    assert (run / "logs").is_dir()


def test_cli(tmp_path, capsys):
    out = tmp_path / "c.yaml"
    assert main(["--seed", "2", "--condition", "C0", "--run-id", "cli1", "--out", str(out)]) == 0
    assert yaml.safe_load(out.read_text(encoding="utf-8"))["name"] == "lab-cli1"


def test_example_compose_is_generated():
    text = Path("compose.yaml").read_text(encoding="utf-8")
    assert yaml.safe_load(text) == gen_compose(build_lures(1, "C1"), "example")
