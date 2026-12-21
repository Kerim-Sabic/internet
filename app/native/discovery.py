"""Physical Ethernet / Wi-Fi adapter discovery (pure logic over backend records).

Hardware evidence comes from MIB_IF_ROW2.InterfaceAndOperStatusFlags:
HardwareInterface and ConnectorPresent must be set, FilterInterface and
EndPointInterface clear. The physical medium then decides the path (802.3 ->
Ethernet; Native 802.11 / Wireless LAN -> Wi-Fi). Virtual switches, Hyper-V /
WSL vEthernet, VirtualBox host-only, Bluetooth PAN, WAN miniports, kernel
debug and Wi-Fi Direct adapters fail these checks; a description deny list is
only a second guard. Discovery never claims VERIFIED.
"""
from __future__ import annotations

import dataclasses
import ipaddress
import re
from typing import Iterable

from app.model import Adapter

from . import _ctypes as t
from ._records import AdapterAddresses, IfRow, IpInterface, NativeError, RouteRow, Unicast

# Second guard only: real NICs never carry these words in their description.
VIRTUAL_HINTS = re.compile(
    r"hyper-v|virtualbox|vmware|virtual|\btap-|wintun|wireguard|zerotier|tailscale|openvpn|"
    r"npcap|loopback|kernel debug|miniport|tunnel|pseudo|wi-fi direct|bluetooth",
    re.IGNORECASE)
VPN_HINTS = re.compile(
    r"\btap-|wintun|wireguard|openvpn|anyconnect|globalprotect|pangp|fortinet|forticlient|"
    r"juniper|pulse secure|ivanti|zscaler|nordlynx|tailscale|zerotier|vpn|ppp|sstp|ikev2|l2tp",
    re.IGNORECASE)
# fec0:0:0:ffff::1..3 are the placeholders Windows lists when no IPv6 DNS is configured.
PLACEHOLDER_DNS = {"fec0:0:0:ffff::1", "fec0:0:0:ffff::2", "fec0:0:0:ffff::3"}

PATH_ORDER = {"Ethernet": 0, "Wi-Fi": 1}


def classify(row: IfRow) -> tuple[str | None, str]:
    """Return (path, reason). path is None when the interface is not physical."""
    if not row.hardware:
        return None, "not_hardware"
    if row.filter:
        return None, "filter_interface"
    if row.endpoint:
        return None, "endpoint_interface"
    if not row.connector_present:
        return None, "no_connector"
    if row.if_type not in (t.IF_TYPE_ETHERNET_CSMACD, t.IF_TYPE_IEEE80211):
        return None, "interface_type"
    if VIRTUAL_HINTS.search(row.description or ""):
        return None, "virtual_description"
    medium = row.physical_medium
    if row.if_type == t.IF_TYPE_IEEE80211 or medium in (t.NDIS_PHYSICAL_MEDIUM_NATIVE_802_11,
                                                        t.NDIS_PHYSICAL_MEDIUM_WIRELESS_LAN):
        if medium in (t.NDIS_PHYSICAL_MEDIUM_NATIVE_802_11, t.NDIS_PHYSICAL_MEDIUM_WIRELESS_LAN):
            return "Wi-Fi", "wifi"
        return None, "medium"
    if medium == t.NDIS_PHYSICAL_MEDIUM_802_3:
        return "Ethernet", "ethernet"
    return None, "medium"


# --------------------------------------------------------------- addresses
def _ip(address: str):
    try:
        return ipaddress.ip_address(address)
    except ValueError:
        return None


def usable(u: Unicast) -> bool:
    """Preferred (or deprecated but still valid) and not duplicate/tentative."""
    return u.dad_state in (t.DAD_PREFERRED, t.DAD_DEPRECATED) and u.valid_lifetime > 0


def is_self_assigned(address: str) -> bool:
    ip = _ip(address)
    return bool(ip and ip.version == 4 and ip.is_link_local)


def split_addresses(unicast: Iterable[Unicast]) -> dict:
    """Group an adapter's unicast addresses, best first, with conflicts kept aside."""
    v4, apipa, v6, link6, conflicts, pending = [], [], [], [], [], []
    for u in unicast:
        ip = _ip(u.address)
        if ip is None or ip.is_loopback or ip.is_unspecified or ip.is_multicast:
            continue
        if u.dad_state == t.DAD_DUPLICATE:
            conflicts.append(u)
            continue
        if not usable(u):
            pending.append(u)
            continue
        if ip.version == 4:
            (apipa if ip.is_link_local else v4).append(u)
        elif ip.is_link_local:
            link6.append(u)
        else:
            v6.append(u)
    # preferred before deprecated; stable (non-random) before temporary; manual/DHCP first
    def key(u: Unicast):
        return (u.dad_state != t.DAD_PREFERRED, u.suffix_origin == t.SUFFIX_RANDOM,
                u.transient, _ip(u.address))
    for group in (v4, apipa, v6, link6):
        group.sort(key=key)
    return {"v4": v4, "apipa": apipa, "v6": v6, "link6": link6, "conflicts": conflicts,
            "pending": pending}


def _gateways(gaa: AdapterAddresses) -> tuple[list[str], list[str]]:
    v4, v6 = [], []
    for g in gaa.gateways:
        ip = _ip(g)
        if ip is None or ip.is_unspecified:
            continue
        (v4 if ip.version == 4 else v6).append(str(ip))
    return list(dict.fromkeys(v4)), list(dict.fromkeys(v6))


def _dns(gaa: AdapterAddresses) -> tuple[str, ...]:
    out = []
    for d in gaa.dns:
        ip = _ip(d)
        if ip is None or str(ip) in PLACEHOLDER_DNS or ip.is_unspecified:
            continue
        out.append(str(ip))
    return tuple(dict.fromkeys(out))


def _speed(bps: int) -> float | None:
    # 0 and ULONG64 max mean "unknown" (e.g. media disconnected)
    if not bps or bps >= 0xFFFFFFFFFFFFFFFF:
        return None
    return round(bps / 1_000_000, 3)


# ------------------------------------------------------------------ VPN
def vpn_evidence(routes: list[RouteRow], rows: dict[int, IfRow], physical: set[int]) -> dict:
    """Default or split-default routes held by non-physical, up interfaces."""
    vpn, other = [], []
    for r in routes:
        if r.loopback or r.index in physical:
            continue
        row = rows.get(r.index)
        if row is None or row.if_type == t.IF_TYPE_SOFTWARE_LOOPBACK:
            continue
        if row.oper_status != t.IF_OPER_UP:
            continue
        item = {"index": r.index, "if_type": row.if_type, "prefix": r.prefix,
                "tunnel_type": row.tunnel_type}
        looks_vpn = (row.if_type in (t.IF_TYPE_PPP, t.IF_TYPE_TUNNEL, t.IF_TYPE_PROP_VIRTUAL)
                     or row.tunnel_type != 0 or bool(VPN_HINTS.search(row.description or "")))
        (vpn if looks_vpn else other).append(item)
    return {"vpn_active": bool(vpn), "vpn_routes": vpn, "virtual_default_route": bool(other),
            "virtual_routes": other}


# ------------------------------------------------------------------ state
def derive_state(path: str, row: IfRow, gaa: AdapterAddresses | None, groups: dict,
                 gw4: list[str], gw6: list[str], wlan: dict | None) -> str:
    if row.admin_status != t.NET_IF_ADMIN_UP or row.oper_status == t.IF_OPER_NOT_PRESENT:
        return "ADAPTER_DISABLED"
    if gaa is None:
        # interface exists but TCP/IP is not bound to it (or it is being removed)
        return "NO_ADDRESS" if row.oper_status == t.IF_OPER_UP else "DISCONNECTED"
    if (row.oper_status != t.IF_OPER_UP or row.media_connect == t.MEDIA_DISCONNECTED
            or row.not_media_connected):
        return "DISCONNECTED"
    if path == "Wi-Fi" and wlan is not None:
        wstate = wlan.get("wlan_state")
        if wstate and wstate != "connected":
            return "DISCONNECTED"
    v4, v6 = groups["v4"], groups["v6"]
    if not v4 and not v6:
        if groups["apipa"]:
            return "SELF_ASSIGNED_ADDRESS"
        return "NO_ADDRESS"
    primary_v4 = bool(v4)
    if (primary_v4 and not gw4) or (not primary_v4 and not gw6):
        return "NO_GATEWAY"
    if path == "Wi-Fi" and wlan is not None and wlan.get("wlan_error") == "permission_denied":
        return "INSUFFICIENT_PERMISSIONS"
    if row.not_authenticated:
        return "UNVERIFIED"
    return "PARTIALLY_VERIFIED"


def wlan_snapshot(backend, guid: str) -> dict:
    """SSID/BSSID/profile/state for discovery details. Never raises."""
    from . import wlan as _wlan
    try:
        info = _wlan.read(backend, guid, quality=False)
    except Exception as exc:  # backend failure is reported, not hidden
        return {"wlan_error": "error", "wlan_error_code": getattr(exc, "code", None)}
    out = {"wlan_state": info.get("state")}
    for key in ("ssid", "bssid", "profile"):
        if info.get(key) is not None:
            out[key] = info[key]
    if info.get("error"):
        out["wlan_error"] = info["error"]
        if info.get("code") is not None:
            out["wlan_error_code"] = info["code"]
    return out


# --------------------------------------------------------------- discover
def build(rows: list[IfRow], addresses: list[AdapterAddresses], routes: list[RouteRow],
          ip_interfaces: list[IpInterface], wlan: dict[str, dict] | None = None,
          errors: list[str] | None = None) -> list[Adapter]:
    """Assemble Adapter objects from raw records. Pure; used by discover()."""
    wlan = wlan or {}
    by_index = {r.index: r for r in rows}
    gaa_by_guid = {a.guid.upper(): a for a in addresses}
    gaa_by_index = {a.index: a for a in addresses}
    ipif = {(i.index, i.family): i for i in ip_interfaces}
    candidates = []
    for row in rows:
        path, _reason = classify(row)
        if path is None:
            continue
        gaa = gaa_by_guid.get(row.guid.upper()) or gaa_by_index.get(row.index)
        candidates.append((path, row, gaa))
    physical = {row.index for _, row, _ in candidates}
    vpn = vpn_evidence(routes, by_index, physical)
    weak = sorted({i.index for i in ip_interfaces if i.weak_host_send and i.connected})

    built = []
    for path, row, gaa in candidates:
        groups = split_addresses(gaa.unicast if gaa else ())
        gw4, gw6 = _gateways(gaa) if gaa else ([], [])
        wl = wlan.get(row.guid.upper()) if path == "Wi-Fi" else None
        state = derive_state(path, row, gaa, groups, gw4, gw6, wl)
        v4, v6 = groups["v4"], groups["v6"]
        if v4:
            primary, gateway = v4[0], (gw4[0] if gw4 else "")
        elif v6:   # sorted preferred first
            primary, gateway = v6[0], (gw6[0] if gw6 else "")
        elif groups["apipa"]:
            primary, gateway = groups["apipa"][0], ""
        else:
            primary, gateway = None, ""
        up = (row.oper_status == t.IF_OPER_UP and row.media_connect == t.MEDIA_CONNECTED
              and row.admin_status == t.NET_IF_ADMIN_UP)
        if path == "Wi-Fi" and wl and wl.get("wlan_state") not in (None, "connected"):
            up = False
        details = {
            "luid": row.luid, "mac": row.mac, "if_type": row.if_type,
            "physical_medium": row.physical_medium,
            "oper_status": t.IF_OPER_STATUS.get(row.oper_status, str(row.oper_status)),
            "admin_status": t.NET_IF_ADMIN_STATUS.get(row.admin_status, str(row.admin_status)),
            "media_connect": t.MEDIA_CONNECT_STATE.get(row.media_connect, str(row.media_connect)),
            "hardware": True, "connector_present": True,
            "not_authenticated": row.not_authenticated, "paused": row.paused,
            "low_power": row.low_power, "ip_bound": gaa is not None,
            "ipv4": [u.address for u in v4], "ipv4_prefix": {u.address: u.prefix for u in v4},
            # 'ipv6' = preferred addresses only (stable before temporary): valid
            # sources for new connections; deprecated ones are listed separately
            "ipv6": [u.address for u in v6 if u.dad_state == t.DAD_PREFERRED],
            "ipv6_prefix": {u.address: u.prefix for u in v6},
            "ipv6_temporary": [u.address for u in v6 if u.suffix_origin == t.SUFFIX_RANDOM],
            "ipv6_deprecated": [u.address for u in v6 if u.dad_state == t.DAD_DEPRECATED],
            "ipv6_link_local": [u.address for u in groups["link6"]],
            "self_assigned": [u.address for u in groups["apipa"]],
            "address_conflict": [u.address for u in groups["conflicts"]],
            "address_pending": [u.address for u in groups["pending"]],
            "gateway6": gw6[0] if gw6 else "", "gateways": gw4 + gw6,
            "vpn_active": vpn["vpn_active"], "vpn_routes": vpn["vpn_routes"],
            "virtual_default_route": vpn["virtual_default_route"],
            "weak_host_send_interfaces": weak,
        }
        if gaa is not None:
            details.update({
                "dhcp": bool(gaa.flags & t.IP_ADAPTER_DHCP_ENABLED),
                "dhcp_server": gaa.dhcp4_server, "dns_suffix": gaa.dns_suffix,
                "ipv4_enabled": bool(gaa.flags & t.IP_ADAPTER_IPV4_ENABLED),
                "ipv6_enabled": bool(gaa.flags & t.IP_ADAPTER_IPV6_ENABLED),
                "metric4": gaa.ipv4_metric, "metric6": gaa.ipv6_metric, "mtu": gaa.mtu,
            })
        for fam in (4, 6):
            i = ipif.get((row.index, fam))
            if i is not None:
                details[f"forwarding{fam}"] = i.forwarding
                details[f"connected{fam}"] = i.connected
        rx, tx = _speed(row.rx_speed_bps), _speed(row.tx_speed_bps)
        details["rx_mbps"], details["tx_mbps"] = rx, tx
        if wl:
            details.update(wl)
        if errors:
            details["errors"] = list(errors)
        built.append(Adapter(
            path=path, index=row.index, guid=row.guid.upper(), name=row.alias,
            description=row.description, up=up,
            address=primary.address if primary else "", prefix=primary.prefix if primary else 0,
            gateway=gateway, dns=_dns(gaa) if gaa else (), speed_mbps=rx if up else None,
            state=state, details=details))
    _mark_shared(built)
    # an address that DAD flagged duplicate, or that two adapters both hold, makes
    # the adapter unverifiable even if another address looks fine
    built = [dataclasses.replace(a, state="UNVERIFIED")
             if a.details.get("address_conflict") and a.state == "PARTIALLY_VERIFIED" else a
             for a in built]
    built.sort(key=lambda a: (PATH_ORDER[a.path], not a.up, not a.gateway,
                              a.details.get("metric4") or 0, a.index))
    return built


def _mark_shared(adapters: list[Adapter]) -> None:
    """Flag adapters on the same IPv4 subnet or with the same address/gateway."""
    nets = {}
    for a in adapters:
        for addr, plen in a.details.get("ipv4_prefix", {}).items():
            try:
                nets.setdefault(ipaddress.ip_interface(f"{addr}/{plen}").network, []).append(a)
            except ValueError:
                pass
    for a in adapters:
        shared, same_address = set(), set()
        for addr, plen in a.details.get("ipv4_prefix", {}).items():
            try:
                net = ipaddress.ip_interface(f"{addr}/{plen}").network
            except ValueError:
                continue
            for other in nets.get(net, ()):
                if other is a:
                    continue
                shared.add(other.index)
                if addr in other.details.get("ipv4", ()):
                    same_address.add(addr)
        a.details["shared_subnet_with"] = sorted(shared)
        if same_address:
            a.details["address_conflict"] = sorted(set(a.details["address_conflict"])
                                                   | same_address)


def discover(backend) -> list[Adapter]:
    """Read the system and build adapters. Raises NativeError if enumeration fails."""
    rows = backend.if_table()
    addresses = backend.adapter_addresses()
    errors = []
    try:
        routes = backend.default_routes()
    except NativeError as exc:
        routes = []
        errors.append(f"default_routes:{exc.code}")
    try:
        ipifs = backend.ip_interfaces()
    except NativeError as exc:
        ipifs = []
        errors.append(f"ip_interfaces:{exc.code}")
    wlan = {}
    for row in rows:
        if classify(row)[0] == "Wi-Fi":
            wlan[row.guid.upper()] = wlan_snapshot(backend, row.guid)
    adapters = build(rows, addresses, routes, ipifs, wlan, errors)
    from . import gateway as _gateway   # read-only neighbor-cache lookup per adapter
    _gateway.annotate(adapters, backend)
    return adapters
