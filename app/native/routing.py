"""Interface- and source-constrained route evidence (GetBestRoute2).

GetBestRoute2 treats the source address as a preference, not a filter: asked
for interface A with a source that lives on interface B it returns B's route
(observed on Windows 11 26300 and consistent with Microsoft Learn's wording).
So the answer is only accepted when the returned interface index equals the
adapter's index and the returned best source equals the requested source.
There is no fallback to an unconstrained or default lookup.
"""
from __future__ import annotations

import ipaddress
import threading
import time

from . import _ctypes as t
from ._records import NativeError, NativeUnavailable

NO_ROUTE_CODES = {t.ERROR_NOT_FOUND, t.ERROR_NETWORK_UNREACHABLE, t.ERROR_HOST_UNREACHABLE}

# Reasons with ok=False. "no_route" is the only one meaning the network itself
# has no path from this interface; the rest mean "cannot attribute / not usable".
REASONS = ("ok", "no_interface", "invalid_destination", "loopback_destination",
           "invalid_source", "family_mismatch", "scope_mismatch", "self_assigned_source",
           "source_scope", "interface_not_found", "interface_disconnected",
           "source_not_on_interface", "source_conflict", "source_not_ready", "no_route",
           "interface_mismatch", "source_mismatch", "loopback_route", "weak_host_send",
           "permission_denied", "api_error", "native_unavailable")

_WEAK_TTL_S = 2.0
_weak_lock = threading.Lock()
_weak_cache: dict[int, tuple[float, list]] = {}


def _parse(text: str):
    """(ip_address, scope or None) from 'addr' or 'addr%scope'."""
    text = (text or "").strip()
    scope = None
    if "%" in text:
        text, _, scope_text = text.partition("%")
        scope = int(scope_text) if scope_text.isdigit() else -1
    return ipaddress.ip_address(text), scope


def _ip_interfaces(backend):
    key = id(backend)
    now = time.monotonic()
    with _weak_lock:
        hit = _weak_cache.get(key)
        if hit and now - hit[0] < _WEAK_TTL_S:
            return hit[1]
    rows = backend.ip_interfaces()
    with _weak_lock:
        _weak_cache[key] = (now, rows)
    return rows


def clear_cache() -> None:
    with _weak_lock:
        _weak_cache.clear()


def route(adapter, destination: str, source: str, backend) -> dict:
    index = int(getattr(adapter, "index", 0) or 0)
    out = {"ok": False, "index": index, "source": str(source or ""), "next_hop": "",
           "reason": "", "destination": str(destination or ""), "requested_index": index,
           "requested_source": str(source or ""), "family": None, "on_link": None}

    def fail(reason, **extra):
        out.update(reason=reason, **extra)
        return out

    if index <= 0:
        return fail("no_interface")
    try:
        dst, dst_scope = _parse(destination)
    except ValueError:
        return fail("invalid_destination")
    try:
        src, src_scope = _parse(source)
    except ValueError:
        return fail("invalid_source")
    out["destination"], out["source"], out["requested_source"] = str(dst), str(src), str(src)
    out["family"] = dst.version
    if dst.version != src.version:
        return fail("family_mismatch")
    for scope in (dst_scope, src_scope):
        if scope is not None and scope != index:
            return fail("scope_mismatch")
    if dst.is_unspecified or dst.is_multicast or (dst.version == 4 and
                                                  dst == ipaddress.IPv4Address("255.255.255.255")):
        return fail("invalid_destination")
    if dst.is_loopback:
        return fail("loopback_destination")
    if src.is_unspecified or src.is_multicast or src.is_loopback:
        return fail("invalid_source")
    if src.version == 4 and src.is_link_local and not dst.is_link_local:
        return fail("self_assigned_source")
    if src.version == 6 and src.is_link_local and not dst.is_link_local:
        return fail("source_scope")

    try:
        ipif = backend.ip_interface(index, dst.version)
        if ipif is None:
            return fail("interface_not_found")
        out["interface_metric"] = ipif.metric
        if not ipif.connected:
            return fail("interface_disconnected")
        entry = backend.unicast_entry(index, str(src), index)
        if entry is None:
            return fail("source_not_on_interface")
        out["dad_state"] = t.DAD_STATE.get(entry.dad_state, str(entry.dad_state))
        if entry.dad_state == t.DAD_DUPLICATE:
            return fail("source_conflict")
        if entry.dad_state not in (t.DAD_PREFERRED, t.DAD_DEPRECATED):
            return fail("source_not_ready")
        out["source_deprecated"] = entry.dad_state == t.DAD_DEPRECATED
        err, row, best = backend.best_route(index, str(src), str(dst), index)
        if err:
            out["code"] = err
            if err in NO_ROUTE_CODES:
                return fail("no_route")
            if err == t.ERROR_FILE_NOT_FOUND:
                return fail("interface_not_found")
            if err == t.ERROR_ACCESS_DENIED:
                return fail("permission_denied")
            return fail("api_error")
        out.update(prefix=row.prefix, route_metric=row.metric, protocol=row.protocol,
                   next_hop=row.next_hop, on_link=row.next_hop == "",
                   metric=row.metric + ipif.metric)
        if row.index != index:
            out["index"] = row.index
            return fail("interface_mismatch", route_index=row.index)
        try:
            best_ip = ipaddress.ip_address(best)
        except ValueError:
            best_ip = None
        if best_ip != src:
            out["source"] = best
            return fail("source_mismatch", best_source=best)
        if row.loopback:
            return fail("loopback_route")
        weak = [i.index for i in _ip_interfaces(backend)
                if i.family == dst.version and i.weak_host_send and i.connected]
        forwarding = [i.index for i in _ip_interfaces(backend)
                      if i.family == dst.version and i.forwarding and i.connected]
        out["forwarding_interfaces"] = forwarding
        if weak:
            # strong host send is what ties the source address to this interface;
            # with weak host send anywhere the egress interface is not provable
            return fail("weak_host_send", weak_host_send_interfaces=weak)
    except NativeUnavailable:
        return fail("native_unavailable")
    except NativeError as exc:
        out["code"] = exc.code
        return fail("permission_denied" if exc.permission else "api_error", api=exc.api)
    out.update(ok=True, reason="ok")
    return out
