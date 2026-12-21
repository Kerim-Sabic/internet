"""Read-only gateway identity from the Windows neighbor (ARP) cache.

A secondary site signal for IPv4 adapters: an HMAC-SHA256 of the default
gateway's Ethernet address, taken from the entry Windows already holds for
exactly (adapter index, gateway). It is read with GetIpNetEntry2, which only
reads the cache. Nothing resolves the address: no ResolveIpNetEntry2, no
SendARP, no scans, no packets. The raw MAC address is never returned, stored or
logged. The hash is keyed with a machine-local key, so it compares only on
this Windows installation, and only for equality.

Anything missing, invalid or unsupported gives ``gateway_identity = None`` and
a ``gateway_identity_status`` saying why. Nothing is guessed.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress

from . import _ctypes as t
from ._records import NativeError, NativeUnavailable

DOMAIN = b"VERA-NOC gateway-identity v1|"
RFC1918 = tuple(ipaddress.IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12",
                                                    "192.168.0.0/16"))

STATUSES = ("ok", "no_ipv4_gateway", "interface_down", "gateway_not_private",
            "gateway_not_on_link", "not_in_cache", "neighbor_unresolved",
            "neighbor_unreachable", "neighbor_mismatch", "not_ethernet_address",
            "invalid_address", "interface_not_found", "permission_denied", "key_unavailable",
            "api_error", "native_unavailable")


def valid_mac(raw: bytes) -> bool:
    """A 6-byte unicast hardware address that is not all zeros."""
    return (len(raw) == 6 and any(raw) and raw != b"\xff" * 6 and not raw[0] & 0x01)


def identity_hash(key: bytes, gateway: str, raw: bytes) -> str:
    message = DOMAIN + ipaddress.IPv4Address(gateway).packed + raw
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def _on_link(gateway: ipaddress.IPv4Address, adapter) -> bool:
    for addr, plen in (adapter.details.get("ipv4_prefix") or {}).items():
        try:
            if gateway in ipaddress.ip_interface(f"{addr}/{plen}").network:
                return True
        except ValueError:
            continue
    return False


def evaluate(adapter, backend) -> tuple[str | None, str, str | None]:
    """(identity or None, status, neighbor state name or None). Never raises."""
    try:
        gw = ipaddress.ip_address(adapter.gateway or "")
    except ValueError:
        return None, "no_ipv4_gateway", None
    if gw.version != 4 or gw.is_unspecified:
        return None, "no_ipv4_gateway", None
    if not adapter.up or adapter.index <= 0:
        return None, "interface_down", None
    if not any(gw in net for net in RFC1918):
        return None, "gateway_not_private", None
    if not _on_link(gw, adapter):
        return None, "gateway_not_on_link", None
    try:
        entry = backend.neighbor(adapter.index, str(gw))
    except NativeUnavailable:
        return None, "native_unavailable", None
    except NativeError as exc:
        if exc.code == t.ERROR_FILE_NOT_FOUND:
            return None, "interface_not_found", None
        return None, "permission_denied" if exc.permission else "api_error", None
    except Exception:
        return None, "api_error", None
    if entry is None:
        return None, "not_in_cache", None
    state = t.NEIGHBOR_STATE.get(entry.state, str(entry.state))
    if entry.index != adapter.index or entry.address != str(gw):
        return None, "neighbor_mismatch", state
    if entry.flags & t.NEIGHBOR_FLAG_UNREACHABLE or entry.state == 0:
        return None, "neighbor_unreachable", state
    if entry.state not in t.NEIGHBOR_RESOLVED:
        return None, "neighbor_unresolved", state
    if len(entry.physical) != 6:
        return None, "not_ethernet_address", state
    if not valid_mac(entry.physical):
        return None, "invalid_address", state
    try:
        key = backend.identity_key()
    except Exception:
        return None, "key_unavailable", state
    if not key:
        return None, "key_unavailable", state
    return identity_hash(key, str(gw), entry.physical), "ok", state


def annotate(adapters, backend) -> None:
    """Add gateway_identity / gateway_identity_status / gateway_neighbor_state."""
    for a in adapters:
        identity, status, state = evaluate(a, backend)
        a.details["gateway_identity"] = identity
        a.details["gateway_identity_status"] = status
        a.details["gateway_neighbor_state"] = state
