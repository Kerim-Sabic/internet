"""Data crossing the native/network, scheduling and storage boundaries.

All times in *_ms fields on Sample are UTC milliseconds unless a duration.
No opaque native handles cross this boundary. Details must be JSON-safe.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

PATHS = ("Ethernet", "Wi-Fi")
STATES = frozenset("""
VERIFIED PARTIALLY_VERIFIED UNVERIFIED DISCONNECTED NO_ADDRESS SELF_ASSIGNED_ADDRESS
NO_GATEWAY WRONG_NETWORK VPN_INTERFERENCE ADAPTER_DISABLED INSUFFICIENT_PERMISSIONS
INITIALIZING""".split())
OUTCOMES = frozenset("""
SUCCESS TIMEOUT LATE_RESPONSE CONNECTION_REFUSED NETWORK_UNREACHABLE HOST_UNREACHABLE
DNS_FAILURE TLS_FAILURE UNEXPECTED_RESPONSE SELF_ASSIGNED_ADDRESS INTERFACE_UNAVAILABLE
PERMISSION_DENIED PROBE_ERROR TARGET_UNVERIFIED MONITORING_GAP""".split())
UNKNOWN = frozenset(("SELF_ASSIGNED_ADDRESS", "INTERFACE_UNAVAILABLE", "PERMISSION_DENIED",
                     "PROBE_ERROR", "TARGET_UNVERIFIED", "MONITORING_GAP"))


@dataclass(frozen=True, slots=True)
class Adapter:
    path: str
    index: int = 0
    guid: str = ""
    name: str = ""
    description: str = ""
    up: bool = False
    address: str = ""
    prefix: int = 0
    gateway: str = ""
    dns: tuple[str, ...] = ()
    speed_mbps: float | None = None
    state: str = "INITIALIZING"
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def identity(self) -> tuple:
        return (self.path, self.guid, self.index, self.address, self.prefix, self.gateway,
                self.up, self.details.get("ssid"), tuple(self.dns),
                tuple(sorted(self.details.get("ipv6") or ())), self.details.get("gateway6"),
                self.details.get("profile"), bool(self.details.get("vpn_active")),
                self.details.get("gateway_identity"), self.details.get("dhcp_server"))

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(slots=True)
class Result:
    outcome: str
    latency_ms: float | None = None
    verification: str = "UNVERIFIED"
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class Sample:
    requested_ms: int
    started_ms: int
    finished_ms: int
    elapsed_ms: float
    delay_ms: float
    path: str
    kind: str
    target: str
    outcome: str
    verification: str
    latency_ms: float | None = None
    details: dict[str, Any] = field(default_factory=dict)
    interval_ms: int = 1000
    generation: int = 0
    baseline: bool = False

    def to_dict(self) -> dict:
        return asdict(self)
