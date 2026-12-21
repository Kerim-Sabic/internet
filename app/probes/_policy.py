"""Which destinations a probe may send packets to.

Probes only ever talk to public Internet addresses, with one narrow exception:
a DNS probe may query a resolver that the adapter itself was configured with
(DHCP/router DNS is usually private). Everything else that is private,
loopback, link-local, multicast, reserved, documentation, carrier-grade NAT,
on the adapter's own subnet or the adapter's gateway is refused before a
socket is created. This is what stops a hostile or broken DNS answer
("DNS rebinding") from steering an HTTPS probe at a router admin page, a
printer or a local service.
"""
from __future__ import annotations

import ipaddress
from typing import Any

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

_NAT64_WKP = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.IPv6Network("64:ff9b:1::/48")
_SIX_TO_FOUR = ipaddress.IPv6Network("2002::/16")
_TEREDO = ipaddress.IPv6Network("2001::/32")
# Ranges Python's is_global does not exclude (or excludes only in newer versions).
_EXTRA_V4 = tuple(ipaddress.IPv4Network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "172.16.0.0/12", "192.0.0.0/29", "192.0.2.0/24", "192.88.99.0/24", "192.168.0.0/16",
    "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
))
_EXTRA_V6 = tuple(ipaddress.IPv6Network(n) for n in (
    "::/128", "::1/128", "::ffff:0:0/96", "::/96", "100::/64", "2001:db8::/32",
    "3fff::/20", "5f00::/16", "fc00::/7", "fe80::/10", "fec0::/10", "ff00::/8",
))

# Host names that can only ever be local.
_LOCAL_SUFFIXES = (".local", ".localhost", ".localdomain", ".internal", ".lan", ".home",
                   ".home.arpa", ".corp", ".intranet", ".private", ".invalid", ".test",
                   ".example", ".onion", ".arpa")


def parse_ip(text: Any) -> IPAddress | None:
    """Parse an IP literal; an IPv6 zone ("%12") is dropped. None if not a literal."""
    if not isinstance(text, str) or not text or len(text) > 64:
        return None
    value = text.strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    value = value.split("%", 1)[0]
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def has_zone(text: str) -> bool:
    return isinstance(text, str) and "%" in text


def same_ip(a: Any, b: Any) -> bool:
    pa, pb = parse_ip(a) if not isinstance(a, ipaddress._BaseAddress) else a, \
        parse_ip(b) if not isinstance(b, ipaddress._BaseAddress) else b
    return pa is not None and pb is not None and pa == pb


def _embedded_v4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    if ip in _NAT64_WKP:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    if ip in _SIX_TO_FOUR:
        return ipaddress.IPv4Address((int(ip) >> 80) & 0xFFFFFFFF)
    return None


def public_reason(ip: IPAddress) -> str | None:
    """None when ip is a public unicast Internet address, else a short reason."""
    if ip.is_unspecified:
        return "unspecified"
    if ip.is_loopback:
        return "loopback"
    if ip.is_multicast:
        return "multicast"
    if ip.is_link_local:
        return "link_local"
    if isinstance(ip, ipaddress.IPv4Address):
        if ip == ipaddress.IPv4Address("255.255.255.255"):
            return "broadcast"
        for net in _EXTRA_V4:
            if ip in net:
                return "non_public"
    else:
        if ip.ipv4_mapped is not None:
            return "ipv4_mapped"
        if ip.scope_id:
            return "scoped"
        if ip in _NAT64_LOCAL:
            return "non_public"
        inner = _embedded_v4(ip)
        if inner is not None and public_reason(inner) is not None:
            return "embedded_non_public"
        if ip in _NAT64_WKP:      # DNS64/NAT64 network: public iff the embedded IPv4 is
            return None
        if ip in _TEREDO or ip in _SIX_TO_FOUR:
            return "transition_address"
        for net in _EXTRA_V6:
            if ip in net:
                return "non_public"
    if ip.is_private or ip.is_reserved or not ip.is_global:
        return "non_public"
    return None


def _adapter_networks(adapter) -> list:
    nets = []
    addr = parse_ip(getattr(adapter, "address", ""))
    prefix = getattr(adapter, "prefix", 0) or 0
    if addr is not None and isinstance(addr, ipaddress.IPv4Address) and 0 < prefix <= 32:
        nets.append(ipaddress.ip_network(f"{addr}/{prefix}", strict=False))
    for entry in (getattr(adapter, "details", {}) or {}).get("ipv6") or ():
        if not isinstance(entry, str):
            continue
        text = entry.split("%", 1)[0]
        if "/" in text:
            try:
                nets.append(ipaddress.ip_network(text, strict=False))
            except ValueError:
                pass
    return nets


def _adapter_neighbours(adapter) -> set:
    found = set()
    details = getattr(adapter, "details", {}) or {}
    for value in (getattr(adapter, "gateway", ""), details.get("gateway6", "")):
        ip = parse_ip(value)
        if ip is not None:
            found.add(ip)
    addr = parse_ip(getattr(adapter, "address", ""))
    if addr is not None:
        found.add(addr)
    for entry in details.get("ipv6") or ():
        ip = parse_ip(str(entry).split("/", 1)[0]) if isinstance(entry, str) else None
        if ip is not None:
            found.add(ip)
    return found


def internet_reason(ip: IPAddress, adapter) -> str | None:
    """None when ip may be contacted as a public Internet target over adapter."""
    reason = public_reason(ip)
    if reason:
        return reason
    if ip in _adapter_neighbours(adapter):
        return "adapter_neighbour"
    for net in _adapter_networks(adapter):
        if ip.version == net.version and ip in net:
            return "on_link"
    return None


def resolver_reason(ip: IPAddress, adapter, zoned: bool = False) -> str | None:
    """None when ip is an acceptable DNS resolver for a probe over adapter.

    Public resolvers are always acceptable. A non-public resolver is accepted
    only when it is one the adapter itself was configured with (adapter.dns).
    Loopback, multicast and unspecified are never acceptable because they
    would bypass the adapter or reach the wrong host.
    """
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
        return "unsafe_resolver"
    if isinstance(ip, ipaddress.IPv4Address) and ip == ipaddress.IPv4Address("255.255.255.255"):
        return "unsafe_resolver"
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return "unsafe_resolver"
    configured = {p for p in (parse_ip(d) for d in getattr(adapter, "dns", ()) or ()) if p}
    if ip in configured:
        return None
    if public_reason(ip) is None:
        return None
    return "resolver_not_configured_on_adapter"


def hostname_reason(host: str) -> str | None:
    """None when host is a plausible public DNS name (not an IP literal)."""
    if not host or len(host) > 253:
        return "invalid_host"
    if parse_ip(host) is not None:
        return "ip_literal_host"
    name = host.rstrip(".").lower()
    if "." not in name:
        return "single_label_host"
    if name == "localhost" or any(name.endswith(s) for s in _LOCAL_SUFFIXES):
        return "local_host_name"
    for label in name.split("."):
        if not label or len(label) > 63 or label.startswith("-") or label.endswith("-"):
            return "invalid_host"
        if not all(c.isalnum() or c == "-" for c in label):
            return "invalid_host"
    return None
