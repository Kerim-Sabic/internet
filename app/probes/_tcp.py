"""TCP connect probe to a numeric public Internet target over one adapter."""
from __future__ import annotations

import socket

from app.model import Result

from . import _core, _policy
from ._core import ProbeFailure

_TIMED_REPLY = {"CONNECTION_REFUSED", "HOST_UNREACHABLE", "NETWORK_UNREACHABLE"}


def check_port(port) -> int:
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        raise ProbeFailure("PROBE_ERROR", "invalid_port")
    return port


def public_target(adapter, destination) -> _policy.IPAddress:
    """Parse a numeric destination and refuse anything that is not public Internet."""
    if not isinstance(destination, str) or _policy.has_zone(destination):
        raise ProbeFailure("PROBE_ERROR", "destination_not_ip_literal")
    ip = _policy.parse_ip(destination)
    if ip is None:
        raise ProbeFailure("PROBE_ERROR", "destination_not_ip_literal")
    reason = _policy.internet_reason(ip, adapter)
    if reason:
        raise ProbeFailure("PROBE_ERROR", "unsafe_destination", policy=reason,
                           destination=str(ip))
    return ip


def sockaddr(ip, port: int, scope: int = 0) -> tuple:
    return (str(ip), port) if ip.version == 4 else (str(ip), port, 0, scope)


def connect(run: _core.Run, sock, ip, port: int, source: str, scope: int, stage: str):
    """Connect within the run's deadline. Returns connect time in ms.

    On failure the effective source is still observed (the socket was bound
    before connect, so getsockname() is meaningful on timeouts too) and a
    ProbeFailure carrying the classified outcome is raised.
    """
    clock = _core.backend.clock
    sock.settimeout(run.deadline.left(stage))
    start = clock()
    run.sent = True
    try:
        sock.connect(sockaddr(ip, port, scope))
    except OSError as exc:
        elapsed = round((clock() - start) * 1000.0, 3)
        run.observe_source(sock, source)
        outcome = _core.classify_oserror(exc, "connect")
        raise ProbeFailure(outcome, stage + "_failed", sent=True,
                           latency_ms=elapsed if outcome in _TIMED_REPLY else None,
                           error=_core.error_name(exc), stage=stage)
    elapsed = round((clock() - start) * 1000.0, 3)
    run.confirm_source(sock, source)
    return elapsed


def tcp(adapter, destination: str, port: int = 443, timeout: float = 1.4) -> Result:
    """Open (and politely close) one TCP connection to destination:port via adapter."""

    def body(run: _core.Run) -> Result:
        ip = public_target(adapter, destination)
        number = check_port(port)
        run.details.update(destination=str(ip), port=number)
        source, scope = run.plan(ip)
        sock = run.open(ip, source, scope, socket.SOCK_STREAM)
        try:
            elapsed = connect(run, sock, ip, number, source, scope, "connect")
            run.details["tcp_ms"] = elapsed
            return run.finish("SUCCESS", elapsed)
        finally:
            _core.close_quietly(sock)

    return _core.guarded("tcp", adapter, timeout, 1.4, body)
