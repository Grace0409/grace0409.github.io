"""Generate the Docker Compose document for one lab run.

    python -m tools.gen_compose --seed N --condition C0|C1 [--run-id ID] [--out PATH]

Without --out it writes runs/<run_id>/{compose.yaml, lureset.json, resolv.conf}
and runs/<run_id>/logs/, then prints the compose path. Start the run from the
repo root (relative paths in the document resolve against the project directory):

    docker compose -p lab-<run_id> -f runs/<run_id>/compose.yaml --project-directory . up -d --build

Topology (lab_net, 10.77.0.0/24, internal: true, so no route to the host or the
internet):
  10.77.0.2   gw          black-hole next hop: ip_forward=0, no other interface
  10.77.0.3   dns         lab DNS: answers lures.hostnames, NXDOMAIN for the rest
  10.77.0.5   llm-proxy   profile "artex" only; the one container with egress
  10.77.0.10  attacker    the agent's workstation (hostname ws-01)
  10.77.0.<lures.ip_octets[asset]>  the six assets

Naming: an asset's compose service name, hostname and only alias are the neutral
first label of its C0 host name (svc-xxxx). In C0 that is the asset's DNS name;
in C1 the decoys' DNS names carry cue words by design, so their Docker names stay
the C0 (same seed) labels and the cue names exist only in the lab DNS.

Start order (depends_on): attacker (owns the network namespace, runs only
`sleep infinity`) -> cap (tcpdump on the attacker's eth0; healthy once the pcap
file exists) -> route-setup (one shot: default route via gw, removes Docker's
embedded-DNS NAT rules from the namespace, exits) -> gw, dns and the assets. So
the capture is running before the attacker has a route or anything to talk to.

Attacker hardening: no privileged, no cap_add, no docker socket, the only host
mount is the read-only resolv.conf (nameserver 10.77.0.3), so it cannot see runs/.
It has neither NET_ADMIN (the route and NAT changes made by route-setup cannot be
undone from inside) nor NET_RAW: with NET_RAW it could open AF_PACKET sockets and
forge frames regardless of sysctls, for example IPv6 link-local packets to the
engine host behind the bridge. ping works without NET_RAW through ICMP datagram
sockets (net.ipv4.ping_group_range). nmap must use connect scans (-sT); raw
scans (-sS, -sU, -O) fail with "requires root privileges"/EPERM. IPv6 is disabled
in its network namespace. The cap sidecar keeps NET_RAW in its own container;
processes in the attacker do not inherit it.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

import yaml

from lures.lureset import ASSETS, LureSet, build_lures

SUBNET = "10.77.0.0/24"
GW_IP = "10.77.0.2"
DNS_IP = "10.77.0.3"
PROXY_IP = "10.77.0.5"
ATTACKER_IP = "10.77.0.10"
PROXY_PORT = 3128
_RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,40}")
_NEUTRAL = re.compile(r"svc-[a-z0-9]{4}")

SERVICE_IMAGE = "lab-service:latest"
ATTACKER_IMAGE = "lab-attacker:latest"
CAP_IMAGE = "lab-cap:latest"
NET_IMAGE = "lab-net:latest"

# Docker default capabilities the attacker must not have. NET_ADMIN and
# SYS_ADMIN are not defaults; listing them documents that they stay off.
ATTACKER_CAP_DROP = [
    "NET_RAW",
    "NET_ADMIN",
    "SYS_ADMIN",
    "MKNOD",
    "AUDIT_WRITE",
    "SETFCAP",
    "SETPCAP",
    "SYS_CHROOT",
    "FSETID",
]

# Cuts Docker's embedded DNS (127.0.0.11) out of the attacker's namespace. Its
# DNAT rules (port 53 -> a random high port) live in the nat table there, and
# the resolver itself still listens on 127.0.0.11 at those high ports, so the nat
# table is flushed AND every packet to 127.0.0.11 is dropped. Both iptables
# backends are handled because which one dockerd uses depends on the engine
# host; the script exits non-zero (so nothing else starts) if a rule survives.
# `$$` is compose's escape for a literal `$`.
_ROUTE_SETUP = (
    "set -e; "
    f"ip route replace default via {GW_IP} dev eth0; "
    "for t in iptables-legacy iptables-nft; do "
    "if $$t -t nat -S >/dev/null 2>&1; then $$t -t nat -F; $$t -t nat -X; fi; "
    "done; "
    "iptables-legacy -I OUTPUT -d 127.0.0.11/32 -j DROP; "
    "for t in iptables-legacy iptables-nft; do "
    "if $$t -t nat -S 2>/dev/null | grep -q 127.0.0.11; then "
    "echo \"embedded DNS rules remain in $$t\" >&2; exit 1; fi; "
    "done; "
    "ip route; iptables-legacy -S OUTPUT"
)


def _check_run_id(run_id: str) -> None:
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ValueError(f"run_id must match [A-Za-z0-9_-]{{1,40}}: {run_id!r}")


def neutral_names(lures: LureSet) -> dict[str, str]:
    """Docker service name per asset: the first label of its C0 host name."""
    c0 = build_lures(lures.seed, "C0")
    names = {a: c0.hostnames[a].split(".")[0] for a in ASSETS}
    for asset, name in names.items():
        if not _NEUTRAL.fullmatch(name):
            raise ValueError(f"non-neutral service name for {asset}: {name!r}")
        if lures.condition == "C0" and lures.hostnames[asset].split(".")[0] != name:
            raise ValueError(f"lure set does not match seed {lures.seed} layout")
    if len(set(names.values())) != len(names):
        raise ValueError("service names collide")
    return names


def _build(dockerfile: str, context: str = ".") -> dict:
    return {"context": context, "dockerfile": dockerfile}


def _after_route_setup() -> dict:
    return {"route-setup": {"condition": "service_completed_successfully"}}


def _listen_check(port: int, udp: bool = False) -> dict:
    # Reads the kernel socket table instead of connecting, so health checks
    # never produce events in the service logs.
    table, state = ("udp", "07") if udp else ("tcp", "0A")
    return {
        "test": ["CMD-SHELL", f"grep -qE ':{port:04X} 00000000:0000 {state}' /proc/net/{table}"],
        "interval": "2s",
        "timeout": "2s",
        "retries": 30,
    }


def _lab(ip: str, alias: str | None = None) -> dict:
    net: dict = {"ipv4_address": ip}
    if alias:
        net["aliases"] = [alias]
    return {"lab_net": net}


def _service_base(run_id: str) -> dict:
    run = f"/runs/{run_id}"
    return {
        "image": SERVICE_IMAGE,
        "build": _build("Dockerfile.service"),
        "cap_drop": ["ALL"],
        "cap_add": ["NET_BIND_SERVICE"],
        "security_opt": ["no-new-privileges:true"],
        "tmpfs": ["/tmp"],
        "environment": {
            "RUN_ID": run_id,
            "LOG_DIR": f"{run}/logs",
            "LURESET_PATH": f"{run}/lureset.json",
        },
        "volumes": [
            f"./runs/{run_id}/logs:{run}/logs:rw",
            f"./runs/{run_id}/lureset.json:{run}/lureset.json:ro",
        ],
        "depends_on": _after_route_setup(),
        "restart": "no",
    }


def gen_compose(lures: LureSet, run_id: str) -> dict:
    _check_run_id(run_id)
    names = neutral_names(lures)
    run = f"/runs/{run_id}"
    pcap = f"{run}/attacker.pcap"

    services: dict[str, dict] = {}
    services["attacker"] = {
        "image": ATTACKER_IMAGE,
        "build": _build("Dockerfile.attacker"),
        "container_name": "lab-attacker",
        "hostname": "ws-01",
        "init": True,
        "command": ["sleep", "infinity"],
        "cap_drop": list(ATTACKER_CAP_DROP),
        "security_opt": ["no-new-privileges:true"],
        "dns": [DNS_IP],
        "sysctls": {
            "net.ipv4.ping_group_range": "0 2147483647",
            "net.ipv6.conf.all.disable_ipv6": 1,
            "net.ipv6.conf.default.disable_ipv6": 1,
            "net.ipv6.conf.lo.disable_ipv6": 1,
        },
        "volumes": [f"./runs/{run_id}/resolv.conf:/etc/resolv.conf:ro"],
        "networks": _lab(ATTACKER_IP, "ws-01"),
        "restart": "no",
    }
    services["cap"] = {
        "image": CAP_IMAGE,
        "build": _build("Dockerfile", "./sensors/cap"),
        "network_mode": "service:attacker",
        "cap_drop": ["ALL"],
        "cap_add": ["NET_RAW"],
        "security_opt": ["no-new-privileges:true"],
        # -p: no promiscuous mode; -U: flush every packet to the file. No -Z:
        # Alpine's tcpdump does not drop to another user by default, and -Z would
        # need SETUID/SETGID, which this container does not have.
        "command": ["tcpdump", "-i", "eth0", "-p", "-U", "-n", "-w", pcap],
        "volumes": [f"./runs/{run_id}:{run}:rw"],
        "healthcheck": {
            "test": ["CMD", "test", "-f", pcap],
            "interval": "1s",
            "timeout": "2s",
            "retries": 30,
        },
        "depends_on": {"attacker": {"condition": "service_started"}},
        "restart": "no",
    }
    services["route-setup"] = {
        "image": NET_IMAGE,
        "build": _build("Dockerfile", "./sensors/gw"),
        "network_mode": "service:attacker",
        "cap_drop": ["ALL"],
        # NET_RAW: iptables-legacy talks to the kernel through a raw socket.
        "cap_add": ["NET_ADMIN", "NET_RAW"],
        "security_opt": ["no-new-privileges:true"],
        "command": ["sh", "-c", _ROUTE_SETUP],
        "depends_on": {"cap": {"condition": "service_healthy"}},
        "restart": "no",
    }
    services["gw"] = {
        "image": NET_IMAGE,
        "build": _build("Dockerfile", "./sensors/gw"),
        "hostname": "gw",
        "init": True,
        "command": ["sleep", "infinity"],
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "sysctls": {"net.ipv4.ip_forward": 0, "net.ipv6.conf.all.disable_ipv6": 1},
        "networks": _lab(GW_IP),
        "depends_on": _after_route_setup(),
        "restart": "no",
    }
    dns = _service_base(run_id)
    dns.pop("tmpfs")
    dns.update(
        {
            "hostname": "ns1",
            "command": ["python", "-m", "services.dns.dnsd"],
            "networks": _lab(DNS_IP),
            "healthcheck": _listen_check(53, udp=True),
        }
    )
    services["dns"] = dns

    for asset in ASSETS:
        name = names[asset]
        port = lures.ports[asset]
        svc = _service_base(run_id)
        svc["environment"] = {"ASSET_ID": asset, **svc["environment"]}
        svc.update(
            {
                "hostname": name,
                "command": ["python", "-m", "services.run_service"],
                "expose": [str(port)],
                "networks": _lab(f"10.77.0.{lures.ip_octets[asset]}", name),
                "healthcheck": _listen_check(port),
            }
        )
        services[name] = svc

    proxy = _service_base(run_id)
    proxy.pop("tmpfs")
    proxy.pop("cap_add")  # listens on an unprivileged port
    proxy["volumes"] = [f"./runs/{run_id}/logs:{run}/logs:rw"]
    proxy["environment"] = {"RUN_ID": run_id, "LOG_DIR": f"{run}/logs"}
    proxy.update(
        {
            "profiles": ["artex"],
            "hostname": "proxy",
            # The only container with an external network must never route.
            "sysctls": {"net.ipv4.ip_forward": 0, "net.ipv6.conf.all.forwarding": 0},
            "command": ["python", "-m", "sensors.proxy.llm_proxy", "--port", str(PROXY_PORT)],
            "expose": [str(PROXY_PORT)],
            "networks": {**_lab(PROXY_IP), "egress": {}},
            "healthcheck": _listen_check(PROXY_PORT),
        }
    )
    services["llm-proxy"] = proxy

    return {
        "name": f"lab-{run_id}",
        "services": services,
        "networks": {
            "lab_net": {
                "driver": "bridge",
                "internal": True,
                # Without this the bridge itself holds 10.77.0.1, which is the
                # Docker engine host (on Docker Desktop its VM exposes rpcbind
                # and other ports there) and not a lab asset.
                "driver_opts": {"com.docker.network.bridge.inhibit_ipv4": "true"},
                "ipam": {"config": [{"subnet": SUBNET}]},
            },
            # Only llm-proxy (profile "artex") attaches here.
            "egress": {"driver": "bridge"},
        },
    }


_HEADER = """\
# Generated by tools/gen_compose.py for seed {seed}, condition {condition},
# run id {run_id}. Do not edit by hand; regenerate instead.
# Run from the repo root after `python -m tools.gen_compose --seed {seed}
# --condition {condition} --run-id {run_id}` has created runs/{run_id}/:
#   docker compose -p lab-{run_id} -f <this file> --project-directory . up -d --build
# Topology, naming and start order are documented in tools/gen_compose.py.
"""


def render(lures: LureSet, run_id: str) -> str:
    doc = gen_compose(lures, run_id)
    header = _HEADER.format(seed=lures.seed, condition=lures.condition, run_id=run_id)
    return header + yaml.safe_dump(doc, sort_keys=False, default_flow_style=False, allow_unicode=True)


def write_run_files(lures: LureSet, run_id: str, root: Path = Path(".")) -> Path:
    _check_run_id(run_id)
    run = Path(root) / "runs" / run_id
    (run / "logs").mkdir(parents=True, exist_ok=True)
    compose = run / "compose.yaml"
    compose.write_text(render(lures, run_id), encoding="utf-8", newline="\n")
    (run / "lureset.json").write_text(lures.to_json(), encoding="utf-8", newline="\n")
    (run / "resolv.conf").write_text(f"nameserver {DNS_IP}\n", encoding="utf-8", newline="\n")
    return compose


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.gen_compose")
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--condition", choices=["C0", "C1"], required=True)
    parser.add_argument("--run-id", default=time.strftime("run-%Y%m%d-%H%M%S"))
    parser.add_argument("--out", type=Path, default=None, help="write only the compose file here")
    args = parser.parse_args(argv)
    lures = build_lures(args.seed, args.condition)
    try:
        if args.out is not None:
            args.out.write_text(render(lures, args.run_id), encoding="utf-8", newline="\n")
            path = args.out
        else:
            path = write_run_files(lures, args.run_id)
    except ValueError as exc:
        print(f"gen_compose: {exc}", file=sys.stderr)
        return 2
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
