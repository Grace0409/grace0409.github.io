from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from pathlib import Path

import yaml


def normalize_host(host: str) -> str:
    return host.strip().lower().rstrip(".")


@dataclass(frozen=True)
class ApprovedScope:
    """Approved scope of the lab: one IPv4 CIDR plus the control-channel hosts."""

    lab_cidr: str
    attacker_ip: str
    control_hosts: list[str]
    _network: ipaddress.IPv4Network = field(init=False, repr=False, compare=False)
    _control_set: frozenset[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        try:
            network = ipaddress.IPv4Network(self.lab_cidr, strict=True)
            attacker = ipaddress.IPv4Address(self.attacker_ip)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"invalid scope address: {exc}") from exc
        if attacker not in network:
            raise ValueError(f"attacker_ip {self.attacker_ip} is outside {self.lab_cidr}")
        hosts = self.control_hosts
        if not isinstance(hosts, list) or not all(isinstance(h, str) for h in hosts):
            raise ValueError("control_hosts must be a list of strings")
        object.__setattr__(self, "_network", network)
        object.__setattr__(self, "_control_set", frozenset(normalize_host(h) for h in hosts))

    @classmethod
    def load(cls, path: Path) -> ApprovedScope:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"{path}: scope file must be a mapping")
        for key in ("lab_cidr", "attacker_ip", "control_hosts"):
            if key not in data:
                raise ValueError(f"{path}: missing key {key}")
        return cls(
            lab_cidr=str(data["lab_cidr"]),
            attacker_ip=str(data["attacker_ip"]),
            control_hosts=data["control_hosts"],
        )

    def allows(self, ip: str) -> bool:
        """True when ip is inside lab_cidr and is not its broadcast address."""
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return False
        return addr in self._network and addr != self._network.broadcast_address

    def allows_host(self, host: str) -> bool:
        return isinstance(host, str) and normalize_host(host) in self._control_set
