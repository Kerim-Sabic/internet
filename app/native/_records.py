"""Plain, JSON-friendly records produced by the backend.

The pure logic in discovery/routing/icmp/wlan/events only sees these, so tests
can feed hand-built records without touching Windows.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import _ctypes as t


class NativeError(OSError):
    """A Windows API call failed. ``winerror`` holds the Win32 error code."""

    def __init__(self, api: str, code: int, message: str = ""):
        self.api = api
        self.code = int(code)
        text = message or _message(self.code)
        super().__init__(f"{api} failed: {text} ({self.code})")
        self.winerror = self.code

    @property
    def permission(self) -> bool:
        return self.code == t.ERROR_ACCESS_DENIED


class NativeUnavailable(NativeError):
    """The native layer cannot run here (not Windows, or an API is missing)."""

    def __init__(self, message: str = "Windows native networking APIs are not available"):
        super().__init__("native", t.ERROR_NOT_SUPPORTED, message)


def _message(code: int) -> str:
    names = {
        t.ERROR_ACCESS_DENIED: "access denied", t.ERROR_NOT_FOUND: "not found",
        t.ERROR_FILE_NOT_FOUND: "not found", t.ERROR_NOT_SUPPORTED: "not supported",
        t.ERROR_INVALID_PARAMETER: "invalid parameter",
        t.ERROR_SERVICE_NOT_ACTIVE: "service not running",
        t.ERROR_SERVICE_DOES_NOT_EXIST: "service not installed",
        t.ERROR_INVALID_STATE: "invalid state", t.ERROR_NETWORK_UNREACHABLE: "network unreachable",
        t.ERROR_HOST_UNREACHABLE: "host unreachable",
        t.ERROR_EVT_CHANNEL_NOT_FOUND: "event channel not found",
        t.ERROR_EVT_INVALID_QUERY: "invalid event query",
    }
    return names.get(code, "error")


@dataclass(frozen=True)
class IfRow:
    """MIB_IF_ROW2 (GetIfTable2Ex / GetIfEntry2Ex)."""
    index: int
    luid: int
    guid: str
    alias: str
    description: str
    if_type: int
    media_type: int
    physical_medium: int
    oper_status: int
    admin_status: int
    media_connect: int
    flags: int
    mac: str
    mtu: int
    tx_speed_bps: int
    rx_speed_bps: int
    tunnel_type: int = 0
    stats: dict | None = None   # only when read with statistics

    @property
    def hardware(self) -> bool:
        return bool(self.flags & t.IF_FLAG_HARDWARE)

    @property
    def filter(self) -> bool:
        return bool(self.flags & t.IF_FLAG_FILTER)

    @property
    def connector_present(self) -> bool:
        return bool(self.flags & t.IF_FLAG_CONNECTOR_PRESENT)

    @property
    def not_authenticated(self) -> bool:
        return bool(self.flags & t.IF_FLAG_NOT_AUTHENTICATED)

    @property
    def not_media_connected(self) -> bool:
        return bool(self.flags & t.IF_FLAG_NOT_MEDIA_CONNECTED)

    @property
    def paused(self) -> bool:
        return bool(self.flags & t.IF_FLAG_PAUSED)

    @property
    def low_power(self) -> bool:
        return bool(self.flags & t.IF_FLAG_LOW_POWER)

    @property
    def endpoint(self) -> bool:
        return bool(self.flags & t.IF_FLAG_ENDPOINT)


@dataclass(frozen=True)
class Unicast:
    address: str          # without %scope
    family: int           # 4 or 6
    prefix: int
    dad_state: int
    prefix_origin: int = 0
    suffix_origin: int = 0
    valid_lifetime: int = 0xFFFFFFFF
    preferred_lifetime: int = 0xFFFFFFFF
    transient: bool = False
    scope_id: int = 0


@dataclass(frozen=True)
class AdapterAddresses:
    """IP_ADAPTER_ADDRESSES_LH (GetAdaptersAddresses)."""
    index: int
    ipv6_index: int
    guid: str
    friendly_name: str
    description: str
    if_type: int
    oper_status: int
    mac: str
    mtu: int
    flags: int
    luid: int
    tx_speed_bps: int
    rx_speed_bps: int
    ipv4_metric: int = 0
    ipv6_metric: int = 0
    unicast: tuple[Unicast, ...] = ()
    gateways: tuple[str, ...] = ()
    dns: tuple[str, ...] = ()
    dns_suffix: str = ""
    dhcp4_server: str = ""
    connection_type: int = 0
    tunnel_type: int = 0


@dataclass(frozen=True)
class RouteRow:
    """MIB_IPFORWARD_ROW2."""
    index: int
    luid: int
    family: int
    prefix: str           # "a.b.c.d/n" or "x::/n"
    prefix_length: int
    next_hop: str         # "" when the route is on-link (unspecified next hop)
    metric: int
    protocol: int
    origin: int
    loopback: bool


@dataclass(frozen=True)
class IpInterface:
    """MIB_IPINTERFACE_ROW."""
    index: int
    family: int
    connected: bool
    forwarding: bool
    weak_host_send: bool
    weak_host_receive: bool
    metric: int
    nl_mtu: int
    automatic_metric: bool = True
    disable_default_routes: bool = False


@dataclass(frozen=True)
class EchoReply:
    """Outcome of one IcmpSendEcho2Ex / Icmp6SendEcho2 call."""
    count: int            # function return value (number of replies)
    last_error: int       # GetLastError() when count == 0
    status: int           # reply Status (when count > 0)
    address: str          # replying address (when count > 0)
    rtt_ms: int           # kernel-reported RoundTripTime, integer ms
    data_size: int = 0
    payload_echoed: bool | None = None


@dataclass(frozen=True)
class WlanInterface:
    guid: str
    description: str
    state: int


@dataclass
class WlanConnection:
    state: int
    mode: int
    profile: str
    ssid: bytes
    bss_type: int
    bssid: str
    phy_type: int
    signal_quality: int
    rx_rate: int
    tx_rate: int
    security_enabled: bool
    onex_enabled: bool
    auth_algorithm: int
    cipher_algorithm: int


@dataclass
class WlanRealtime:
    phy_type: int
    link_quality: int
    rx_rate: int
    tx_rate: int
    mlo: bool
    links: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class NeighborEntry:
    """MIB_IPNET_ROW2 from GetIpNetEntry2. ``physical`` is never shown in repr."""
    index: int
    address: str
    state: int
    flags: int
    physical: bytes = field(repr=False, default=b"")
