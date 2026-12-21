"""Shared machinery: adapter checks, interface binding, route evidence, results.

Every adapter-bound probe follows the same fail-closed sequence:

1. validate the adapter (path, index, up, state, usable source address);
2. pick the source address on that adapter for the destination's family;
3. ask app.native.route() for the best route constrained to (index, source);
   it must be ok and name the same index and source, otherwise no packet is sent;
4. create the socket, set IP_UNICAST_IF (IPv4, index in network byte order) or
   IPV6_UNICAST_IF (IPv6, host byte order), read it back with getsockopt and
   compare (Windows returns both in host byte order), then bind to the source;
5. connect and compare getsockname() with the source (effective source);
6. after the exchange ask route() again; it must still match.

Only when 3-6 all hold is a result VERIFIED. A mismatch found after packets
were sent turns the result into PROBE_ERROR (unknown), never a success or an
outage, with the observed outcome kept in details.
"""
from __future__ import annotations

import errno as _errno
import ipaddress
import socket
import ssl
import struct
import sys
import time
from typing import Any, Callable

from app.model import PATHS, Result

from . import _policy

IPPROTO_IP = 0
IPPROTO_IPV6 = 41
IP_UNICAST_IF = 31            # ws2ipdef.h
IPV6_UNICAST_IF = 31          # ws2ipdef.h
IPPROTO_TCP = 6
# ws2ipdef.h value (Microsoft Learn documents the option, not its number). Best effort:
# a refusal to set it is ignored; it only turns ICMP unreachable into a fast error.
TCP_FAIL_CONNECT_ON_ICMP_ERROR = 18
FAIL_CONNECT_ON_ICMP = True

USABLE_STATES = frozenset({"VERIFIED", "PARTIALLY_VERIFIED", "UNVERIFIED", "NO_GATEWAY",
                           "WRONG_NETWORK", "VPN_INTERFERENCE"})
_STATE_OUTCOME = {
    "SELF_ASSIGNED_ADDRESS": "SELF_ASSIGNED_ADDRESS",
    "INSUFFICIENT_PERMISSIONS": "PERMISSION_DENIED",
}

# errno / WinError -> outcome. Stage-dependent codes are handled in classify_oserror.
_WIN = {
    10061: "CONNECTION_REFUSED", 10051: "NETWORK_UNREACHABLE", 1231: "NETWORK_UNREACHABLE",
    10065: "HOST_UNREACHABLE", 1232: "HOST_UNREACHABLE", 10060: "TIMEOUT", 1460: "TIMEOUT",
    10013: "PERMISSION_DENIED", 5: "PERMISSION_DENIED", 10049: "INTERFACE_UNAVAILABLE",
    10050: "INTERFACE_UNAVAILABLE", 1214: "INTERFACE_UNAVAILABLE",
}
_ERRNO = {
    _errno.ECONNREFUSED: "CONNECTION_REFUSED", _errno.ENETUNREACH: "NETWORK_UNREACHABLE",
    _errno.EHOSTUNREACH: "HOST_UNREACHABLE", _errno.ETIMEDOUT: "TIMEOUT",
    _errno.EACCES: "PERMISSION_DENIED", _errno.EPERM: "PERMISSION_DENIED",
    _errno.EADDRNOTAVAIL: "INTERFACE_UNAVAILABLE", _errno.ENETDOWN: "INTERFACE_UNAVAILABLE",
}
_RESET_WIN = {10054, 10053, 10052}
_RESET_ERRNO = {_errno.ECONNRESET, _errno.ECONNABORTED, getattr(_errno, "ENETRESET", -1)}


class ProbeFailure(Exception):
    """Raised inside a probe to stop it with a classified outcome."""

    def __init__(self, outcome: str, reason: str, *, sent: bool = False,
                 latency_ms: float | None = None, **extra: Any):
        super().__init__(reason)
        self.outcome = outcome
        self.reason = reason
        self.sent = sent
        self.latency_ms = latency_ms
        self.extra = extra


class Backend:
    """Real system hooks. Tests replace app.probes._core.backend with a fake."""

    def supported(self) -> bool:
        return sys.platform == "win32"

    def route(self, adapter, destination: str, source: str) -> dict:
        from app import native  # lazy: probes import cleanly without the native layer
        return native.route(adapter, destination, source)

    def socket(self, family: int, kind: int):
        return socket.socket(family, kind)

    def clock(self) -> float:
        return time.monotonic()

    def ssl_context(self) -> ssl.SSLContext:
        ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
        try:  # Windows ROOT store is filled on demand; add the Mozilla set when bundled.
            import certifi
            ctx.load_verify_locations(cafile=certifi.where())
        except Exception:
            pass
        return ctx


backend: Backend = Backend()


# ----------------------------------------------------------------- deadlines
class Deadline:
    """One monotonic budget shared by every stage of a probe."""

    def __init__(self, timeout: float):
        self.clock = backend.clock
        self.start = self.clock()
        self.end = self.start + max(0.0, float(timeout))

    def remaining(self) -> float:
        return self.end - self.clock()

    def left(self, stage: str) -> float:
        """Remaining seconds, or ProbeFailure(TIMEOUT) when the budget is spent."""
        rest = self.remaining()
        if rest <= 0:
            raise ProbeFailure("TIMEOUT", "deadline", sent=True, stage=stage)
        return rest

    def ms_since(self, mark: float) -> float:
        return round((self.clock() - mark) * 1000.0, 3)


def check_timeout(value: Any, default: float, limit: float = 30.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ProbeFailure("PROBE_ERROR", "invalid_timeout")
    if not (number > 0) or number != number:
        raise ProbeFailure("PROBE_ERROR", "invalid_timeout")
    return min(number, limit)


# ----------------------------------------------------------------- errors
def oserror_code(exc: BaseException) -> int | None:
    win = getattr(exc, "winerror", None)
    if isinstance(win, int):
        return win
    num = getattr(exc, "errno", None)
    return num if isinstance(num, int) else None


def classify_oserror(exc: BaseException, stage: str) -> str:
    """Map a socket error to an outcome. stage: connect, udp, exchange, tls, http, bind."""
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "TIMEOUT"
    win = getattr(exc, "winerror", None)
    num = getattr(exc, "errno", None)
    if win in _RESET_WIN or num in _RESET_ERRNO:
        if stage == "udp":
            return "CONNECTION_REFUSED"   # ICMP port unreachable on a connected UDP socket
        if stage == "connect":
            return "CONNECTION_REFUSED"
        if stage == "tls":
            return "TLS_FAILURE"
        return "UNEXPECTED_RESPONSE"
    if win in _WIN:
        return _WIN[win]
    if num in _ERRNO:
        return _ERRNO[num]
    return "PROBE_ERROR"


def error_name(exc: BaseException) -> str:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "timeout"
    code = oserror_code(exc)
    return f"{type(exc).__name__}:{code}" if code is not None else type(exc).__name__


# ----------------------------------------------------------------- adapter
def adapter_problem(adapter) -> tuple[str, str] | None:
    """(outcome, reason) when the adapter must not be probed, else None."""
    if adapter is None or not hasattr(adapter, "index"):
        return "PROBE_ERROR", "no_adapter"
    if getattr(adapter, "path", None) not in PATHS:
        return "PROBE_ERROR", "invalid_path"
    index = getattr(adapter, "index", 0)
    if not isinstance(index, int) or isinstance(index, bool) or not 0 < index < 2 ** 32:
        return "INTERFACE_UNAVAILABLE", "invalid_index"
    state = getattr(adapter, "state", "")
    if state in _STATE_OUTCOME:
        return _STATE_OUTCOME[state], "adapter_state_" + state.lower()
    if state not in USABLE_STATES:
        return "INTERFACE_UNAVAILABLE", "adapter_state_" + str(state).lower()
    if not getattr(adapter, "up", False):
        return "INTERFACE_UNAVAILABLE", "adapter_down"
    return None


def _ipv6_candidates(adapter) -> list[ipaddress.IPv6Address]:
    out = []
    details = getattr(adapter, "details", {}) or {}
    # app.native: 'ipv6' = preferred global/ULA (stable first), link-local separately.
    entries = list(details.get("ipv6") or ()) + list(details.get("ipv6_link_local") or ())
    for entry in entries:
        if isinstance(entry, str):
            ip = _policy.parse_ip(entry.split("/", 1)[0])
            if isinstance(ip, ipaddress.IPv6Address):
                out.append(ip)
    return out


def choose_source(adapter, destination: ipaddress._BaseAddress) -> tuple[str, int]:
    """(source address text, scope id) on adapter for destination's family."""
    if isinstance(destination, ipaddress.IPv4Address):
        src = _policy.parse_ip(getattr(adapter, "address", ""))
        if not isinstance(src, ipaddress.IPv4Address) or src.is_unspecified:
            raise ProbeFailure("INTERFACE_UNAVAILABLE", "no_ipv4_source")
        if src.is_link_local:
            raise ProbeFailure("SELF_ASSIGNED_ADDRESS", "self_assigned_source")
        if src.is_loopback or src.is_multicast:
            raise ProbeFailure("INTERFACE_UNAVAILABLE", "invalid_source")
        return str(src), 0
    candidates = [c for c in _ipv6_candidates(adapter)
                  if not (c.is_loopback or c.is_multicast or c.is_unspecified)]
    if destination.is_link_local:
        pick = [c for c in candidates if c.is_link_local]
        scope = adapter.index
    elif destination.is_private:   # ULA resolver: prefer a ULA source, else global
        pick = [c for c in candidates if c.is_private and not c.is_link_local] or \
               [c for c in candidates if c.is_global]
        scope = 0
    else:
        pick = [c for c in candidates if c.is_global and c.ipv4_mapped is None]
        scope = 0
    if not pick:
        raise ProbeFailure("INTERFACE_UNAVAILABLE", "no_ipv6_source")
    return str(pick[0]), scope


# ----------------------------------------------------------------- route
_ROUTE_KEYS = ("ok", "index", "source", "next_hop", "reason", "on_link", "code", "prefix",
               "metric", "dad_state", "source_deprecated")
# app.native.route reasons (ok=False) that describe the adapter, not the network.
_ROUTE_REASON = {
    "no_interface": "INTERFACE_UNAVAILABLE", "interface_not_found": "INTERFACE_UNAVAILABLE",
    "interface_disconnected": "INTERFACE_UNAVAILABLE",
    "source_not_on_interface": "INTERFACE_UNAVAILABLE",
    "source_not_ready": "INTERFACE_UNAVAILABLE", "source_conflict": "INTERFACE_UNAVAILABLE",
    "self_assigned_source": "SELF_ASSIGNED_ADDRESS", "permission_denied": "PERMISSION_DENIED",
}


def _route_view(route: Any) -> dict:
    if not isinstance(route, dict):
        return {"ok": False, "reason": "malformed_route"}
    view = {}
    for key in _ROUTE_KEYS:
        if key not in route and key not in ("ok", "index", "source", "next_hop", "reason"):
            continue
        value = route.get(key)
        if isinstance(value, (bool, int, float, str)) or value is None:
            view[key] = value
        else:
            view[key] = str(value)
    return view


def route_problem(route: dict, adapter, source: str) -> tuple[str, str] | None:
    """None when the constrained route is usable evidence for (adapter, source)."""
    if route.get("ok") is not True:
        reason = str(route.get("reason") or "")
        if reason.startswith("no_route"):
            return "NETWORK_UNREACHABLE", "no_route"   # the only "network has no path"
        if reason in _ROUTE_REASON:
            return _ROUTE_REASON[reason], "route_" + reason
        return "PROBE_ERROR", "route_failed"
    index = route.get("index")
    if not isinstance(index, int) or isinstance(index, bool) or index != adapter.index:
        return "PROBE_ERROR", "route_index_mismatch"
    if not _policy.same_ip(str(route.get("source") or ""), source):
        return "PROBE_ERROR", "route_source_mismatch"
    return None


def get_route(adapter, destination: str, source: str) -> dict:
    try:
        return _route_view(backend.route(adapter, destination, source))
    except ImportError:
        return {"ok": False, "reason": "native_unavailable"}
    except Exception as exc:  # native layer must never crash a probe
        return {"ok": False, "reason": "route_error:" + type(exc).__name__}


# ----------------------------------------------------------------- probe run
class Run:
    """State and evidence for one adapter-bound probe."""

    def __init__(self, kind: str, adapter, timeout: float):
        self.kind = kind
        self.adapter = adapter
        self.deadline = Deadline(timeout)
        self.details: dict[str, Any] = {
            "path": getattr(adapter, "path", None),
            "index": getattr(adapter, "index", None),
            "timeout_s": round(timeout, 3),
        }
        self.evidence = {"route": False, "binding": False, "source": False}
        self.routes: list[tuple[str, str, dict]] = []   # (destination, source, before)
        self.sent = False

    # -- preflight --------------------------------------------------------
    def preflight(self) -> None:
        if not backend.supported():
            raise ProbeFailure("PROBE_ERROR", "unsupported_platform")
        problem = adapter_problem(self.adapter)
        if problem:
            raise ProbeFailure(problem[0], problem[1])

    def plan(self, destination: ipaddress._BaseAddress) -> tuple[str, int]:
        """Choose the source for destination and check the constrained route."""
        source, scope = choose_source(self.adapter, destination)
        self.details.setdefault("source", source)
        dest_text = str(destination)
        route = get_route(self.adapter, dest_text, source)
        if not self.routes:
            self.details["route"] = route
        problem = route_problem(route, self.adapter, source)
        if problem:
            raise ProbeFailure(problem[0], problem[1], route_checked=dest_text)
        self.routes.append((dest_text, source, route))
        self.evidence["route"] = True
        return source, scope

    # -- sockets ----------------------------------------------------------
    def open(self, destination: ipaddress._BaseAddress, source: str, scope: int, kind: int):
        family = socket.AF_INET6 if destination.version == 6 else socket.AF_INET
        try:
            sock = backend.socket(family, kind)
        except OSError as exc:
            raise ProbeFailure("PROBE_ERROR", "socket_failed", error=error_name(exc))
        try:
            self._bind(sock, family, kind, source, scope)
        except BaseException:
            close_quietly(sock)
            raise
        return sock

    def _bind(self, sock, family: int, kind: int, source: str, scope: int) -> None:
        index = self.adapter.index
        if family == socket.AF_INET:
            level, option, wire = IPPROTO_IP, IP_UNICAST_IF, struct.pack("!I", index)
            name = "IP_UNICAST_IF"
        else:
            level, option, wire = IPPROTO_IPV6, IPV6_UNICAST_IF, struct.pack("=I", index)
            name = "IPV6_UNICAST_IF"
        binding = {"option": name, "requested": index, "observed": None, "ok": False}
        self.details["binding"] = binding
        self.evidence["binding"] = False
        self.evidence["source"] = False
        try:
            sock.setsockopt(level, option, wire)
        except OSError as exc:
            raise ProbeFailure(classify_bind_error(exc), "binding_rejected", error=error_name(exc))
        try:
            raw = sock.getsockopt(level, option, 4)
        except OSError as exc:
            raise ProbeFailure("PROBE_ERROR", "binding_unreadable", error=error_name(exc))
        observed = struct.unpack("=I", raw)[0] if isinstance(raw, (bytes, bytearray)) \
            and len(raw) == 4 else (raw if isinstance(raw, int) else None)
        binding["observed"] = observed
        if observed != index:
            raise ProbeFailure("PROBE_ERROR", "binding_not_verified")
        binding["ok"] = True
        self.evidence["binding"] = True
        address = (source, 0) if family == socket.AF_INET else (source, 0, 0, scope)
        try:
            sock.bind(address)
        except OSError as exc:
            raise ProbeFailure(classify_bind_error(exc), "source_bind_failed", error=error_name(exc))
        if kind == socket.SOCK_STREAM and FAIL_CONNECT_ON_ICMP:
            try:  # connect() then returns WSAEHOSTUNREACH on ICMP errors instead of waiting
                sock.setsockopt(IPPROTO_TCP, TCP_FAIL_CONNECT_ON_ICMP_ERROR, 1)
            except (OSError, TypeError, ValueError):
                pass

    def observe_source(self, sock, source: str) -> bool:
        """Record the effective source; True when it is the adapter source."""
        try:
            local = sock.getsockname()
        except OSError as exc:
            self.details["effective_source"] = None
            self.details.setdefault("source_error", error_name(exc))
            self.evidence["source"] = False
            return False
        effective = local[0] if isinstance(local, tuple) and local else None
        self.details["effective_source"] = str(effective) if effective is not None else None
        ok = _policy.same_ip(str(effective), source)
        self.evidence["source"] = ok
        return ok

    def confirm_source(self, sock, source: str) -> None:
        """Effective source after connect must be the adapter source, else stop."""
        if not self.observe_source(sock, source):
            raise ProbeFailure("PROBE_ERROR", "effective_source_mismatch", sent=self.sent)

    # -- result -----------------------------------------------------------
    def finish(self, outcome: str, latency_ms: float | None, reason: str | None = None,
               sent: bool | None = None) -> Result:
        sent = self.sent if sent is None else sent
        details = self.details
        if reason:
            details["reason"] = reason
        after_ok = bool(self.routes)
        if self.routes:
            afters = []
            for dest, source, before in self.routes:
                after = get_route(self.adapter, dest, source)
                afters.append(after)
                if route_problem(after, self.adapter, source) or \
                        str(after.get("next_hop")) != str(before.get("next_hop")):
                    after_ok = False
            details["route_after"] = afters[0] if len(afters) == 1 else afters
            if len(self.routes) > 1:
                details["routes"] = [before for _, _, before in self.routes]
        details["evidence"] = dict(self.evidence, route_after=after_ok)
        intact = bool(self.routes) and after_ok and all(self.evidence.values())
        if sent and not intact:
            # Packets left but binding, effective source or route evidence is missing or
            # changed underneath: the result cannot be attributed to this adapter.
            details["observed_outcome"] = outcome
            if outcome != "PROBE_ERROR" or not reason:
                details["reason"] = "route_changed" if self.routes and not after_ok \
                    else "evidence_incomplete"
            return Result("PROBE_ERROR", None, "UNVERIFIED", details)
        if outcome == "PROBE_ERROR":
            verification = "UNVERIFIED"      # the probe itself could not measure
        elif intact:
            verification = "VERIFIED"
        elif self.evidence["route"] and after_ok and not sent:
            verification = "PARTIALLY_VERIFIED"
        else:
            verification = "UNVERIFIED"
        return Result(outcome, latency_ms, verification, details)

    def fail(self, failure: ProbeFailure) -> Result:
        for key, value in failure.extra.items():
            self.details.setdefault(key, value)
        sent = self.sent or failure.sent
        if failure.outcome == "NETWORK_UNREACHABLE" and failure.reason == "no_route" \
                and not sent:
            # Constrained route lookup on this adapter found nothing: local evidence only.
            self.details["reason"] = "no_route"
            return Result("NETWORK_UNREACHABLE", None, "PARTIALLY_VERIFIED", self.details)
        return self.finish(failure.outcome, failure.latency_ms, failure.reason, sent)


def classify_bind_error(exc: BaseException) -> str:
    outcome = classify_oserror(exc, "bind")
    if outcome in ("INTERFACE_UNAVAILABLE", "PERMISSION_DENIED"):
        return outcome
    return "INTERFACE_UNAVAILABLE" if oserror_code(exc) in (10022, _errno.EINVAL) else "PROBE_ERROR"


def close_quietly(sock) -> None:
    try:
        sock.close()
    except Exception:
        pass


def guarded(kind: str, adapter, timeout: Any, default: float,
            body: Callable[[Run], Result]) -> Result:
    """Run body with uniform validation and error capture. Never raises."""
    try:
        seconds = check_timeout(timeout, default)
    except ProbeFailure as failure:
        return Result(failure.outcome, None, "UNVERIFIED",
                      {"reason": failure.reason, "path": getattr(adapter, "path", None)})
    run = Run(kind, adapter, seconds)
    try:
        run.preflight()
        return body(run)
    except ProbeFailure as failure:
        return run.fail(failure)
    except Exception as exc:  # last line of defence: a probe never raises
        run.details["error"] = type(exc).__name__
        return run.finish("PROBE_ERROR", None, "internal_error")
