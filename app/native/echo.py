"""ICMP echo bound to an adapter by explicit source address.

Sequence (fail closed): pick a source on the adapter -> route() must be ok for
(index, source) -> one IcmpSendEcho2Ex / Icmp6SendEcho2 with that source ->
route() again; a change in between makes the result PROBE_ERROR. ICMP results
are never VERIFIED: the API cannot prove which interface carried the packet,
only that strong-host routing for that source points at the adapter.
"""
from __future__ import annotations

import ipaddress
import math
import time

from app.model import Result

from . import _ctypes as t
from . import routing
from ._records import NativeError, NativeUnavailable

PAYLOAD = b"VERA-NOC echo 0123456789abcdefgh"   # 32 bytes, same size as Windows ping
MAX_TIMEOUT_S = 60.0
clock = time.perf_counter                     # monotonic; tests may replace

ROUTE_OUTCOME = {
    "no_route": "NETWORK_UNREACHABLE",
    "no_interface": "INTERFACE_UNAVAILABLE", "interface_not_found": "INTERFACE_UNAVAILABLE",
    "interface_disconnected": "INTERFACE_UNAVAILABLE",
    "source_not_on_interface": "INTERFACE_UNAVAILABLE",
    "source_conflict": "INTERFACE_UNAVAILABLE", "source_not_ready": "INTERFACE_UNAVAILABLE",
    "self_assigned_source": "SELF_ASSIGNED_ADDRESS",
    "permission_denied": "PERMISSION_DENIED",
}
# IP_STATUS -> outcome (IPv4 and IPv6 share most numbers; see IPExport.h)
STATUS_OUTCOME = {
    11010: "TIMEOUT",
    11002: "NETWORK_UNREACHABLE", 11012: "NETWORK_UNREACHABLE",
    11003: "HOST_UNREACHABLE", 11040: "HOST_UNREACHABLE",
    11004: "UNEXPECTED_RESPONSE", 11005: "UNEXPECTED_RESPONSE", 11013: "UNEXPECTED_RESPONSE",
    11014: "UNEXPECTED_RESPONSE", 11015: "UNEXPECTED_RESPONSE", 11016: "UNEXPECTED_RESPONSE",
    11041: "UNEXPECTED_RESPONSE", 11044: "UNEXPECTED_RESPONSE",
    t.ERROR_NETWORK_UNREACHABLE: "NETWORK_UNREACHABLE",
    t.ERROR_HOST_UNREACHABLE: "HOST_UNREACHABLE",
    t.ERROR_ACCESS_DENIED: "PERMISSION_DENIED",
}
ATTRIBUTABLE = {"SUCCESS", "TIMEOUT", "LATE_RESPONSE", "NETWORK_UNREACHABLE",
                "HOST_UNREACHABLE", "UNEXPECTED_RESPONSE"}


def status_name(code: int, v6: bool) -> str:
    if v6 and code in t.IP_STATUS_V6:
        return t.IP_STATUS_V6[code]
    return t.IP_STATUS.get(code, f"WIN32_{code}")


def select_source(adapter, destination) -> tuple[str | None, str]:
    """(source, reason) for the destination's family, best address first."""
    d = adapter.details or {}
    if destination.version == 4:
        cands = list(d.get("ipv4") or [])
        if not cands and adapter.address and ":" not in adapter.address:
            cands = [adapter.address]
        if cands:
            return cands[0], "ipv4"
        if destination.is_link_local and d.get("self_assigned"):
            return d["self_assigned"][0], "self_assigned"
        if d.get("self_assigned"):
            return None, "self_assigned_only"
        return None, "no_ipv4_address"
    if destination.is_link_local:
        link = list(d.get("ipv6_link_local") or [])
        return (link[0], "ipv6_link_local") if link else (None, "no_ipv6_link_local")
    deprecated = set(d.get("ipv6_deprecated") or ())
    cands = [a for a in d.get("ipv6") or () if a not in deprecated] or list(d.get("ipv6") or ())
    if not cands and adapter.address and ":" in adapter.address:
        cands = [adapter.address]
    return (cands[0], "ipv6") if cands else (None, "no_ipv6_address")


def _same_route(a: dict, b: dict) -> bool:
    return (a.get("ok") is True and b.get("ok") is True and a.get("index") == b.get("index")
            and a.get("source") == b.get("source") and a.get("next_hop") == b.get("next_hop"))


def icmp(adapter, destination: str, timeout: float, backend, *, source: str | None = None,
         payload: bytes = PAYLOAD) -> Result:
    details = {"destination": str(destination), "index": getattr(adapter, "index", None),
               "path": getattr(adapter, "path", None), "sent": False}
    try:
        timeout = float(timeout)
    except (TypeError, ValueError):
        timeout = float("nan")
    if not math.isfinite(timeout) or timeout <= 0 or timeout > MAX_TIMEOUT_S:
        details["reason"] = "invalid_timeout"
        return Result("PROBE_ERROR", None, "UNVERIFIED", details)
    timeout_ms = max(1, int(math.ceil(timeout * 1000)))
    details["timeout_ms"] = timeout_ms
    try:
        dst = ipaddress.ip_address(str(destination).split("%")[0])
    except ValueError:
        details["reason"] = "invalid_destination"
        return Result("PROBE_ERROR", None, "UNVERIFIED", details)
    details["destination"], details["family"] = str(dst), dst.version
    if source is None:
        source, why = select_source(adapter, dst)
        if source is None:
            details["reason"] = why
            outcome = "SELF_ASSIGNED_ADDRESS" if why == "self_assigned_only" else \
                "INTERFACE_UNAVAILABLE"
            return Result(outcome, None, "UNVERIFIED", details)
    details["source"] = source

    before = routing.route(adapter, str(dst), source, backend)
    details["route"] = before
    if not before.get("ok"):
        details["reason"] = "route:" + str(before.get("reason"))
        outcome = ROUTE_OUTCOME.get(before.get("reason"), "PROBE_ERROR")
        return Result(outcome, None, "UNVERIFIED", details)

    details["payload_bytes"] = len(payload)
    started = clock()
    try:
        reply = backend.icmp_echo(source, str(dst), adapter.index, timeout_ms, payload)
    except NativeUnavailable:
        details["reason"] = "native_unavailable"
        return Result("PROBE_ERROR", None, "UNVERIFIED", details)
    except NativeError as exc:
        details.update(reason="icmp_api", api=exc.api, code=exc.code,
                       elapsed_ms=round((clock() - started) * 1000, 3))
        outcome = "PERMISSION_DENIED" if exc.permission else "PROBE_ERROR"
        return Result(outcome, None, "UNVERIFIED", details)
    elapsed_ms = round((clock() - started) * 1000, 3)
    details.update(sent=True, elapsed_ms=elapsed_ms, replies=reply.count)

    v6 = dst.version == 6
    if reply.count > 0:
        code = reply.status
        details.update(reply_address=reply.address, rtt_reported_ms=reply.rtt_ms,
                       payload_echoed=reply.payload_echoed)
    else:
        code = reply.last_error
    details.update(icmp_status=code, icmp_status_name=status_name(code, v6))

    if code == 0 and reply.count > 0:
        try:
            from_destination = ipaddress.ip_address(reply.address) == dst
        except ValueError:
            from_destination = False
        if not from_destination:
            outcome = "UNEXPECTED_RESPONSE"
        elif elapsed_ms > timeout_ms:
            outcome = "LATE_RESPONSE"
        else:
            outcome = "SUCCESS"
    elif code == 0:
        outcome = "PROBE_ERROR"
        details["reason"] = "no_reply_no_status"
    else:
        outcome = STATUS_OUTCOME.get(code, "PROBE_ERROR")

    after = routing.route(adapter, str(dst), source, backend)
    details["route_after"] = after
    if not _same_route(before, after):
        details.update(observed_outcome=outcome, reason="route_changed")
        return Result("PROBE_ERROR", None, "UNVERIFIED", details)
    verification = "PARTIALLY_VERIFIED" if outcome in ATTRIBUTABLE else "UNVERIFIED"
    latency = elapsed_ms if outcome in ("SUCCESS", "LATE_RESPONSE") else None
    return Result(outcome, latency, verification, details)
