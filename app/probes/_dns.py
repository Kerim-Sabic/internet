"""Direct DNS probe to one resolver over one adapter (UDP, TCP on truncation)."""
from __future__ import annotations

import secrets
import socket
import struct

from app.model import Result

from . import _core, _dnswire, _policy, _tcp
from ._core import ProbeFailure

DNS_PORT = 53
MAX_IGNORED = 32
_RCODE_REASON = {"NXDOMAIN": "nxdomain", "SERVFAIL": "servfail", "REFUSED": "refused",
                 "FORMERR": "formerr", "NOTIMP": "notimp"}


def resolver_target(adapter, server):
    """Parse and vet a resolver literal. Returns (ip, scope)."""
    if not isinstance(server, str):
        raise ProbeFailure("PROBE_ERROR", "resolver_not_ip_literal")
    ip = _policy.parse_ip(server)
    if ip is None:
        raise ProbeFailure("PROBE_ERROR", "resolver_not_ip_literal")
    scope = 0
    if _policy.has_zone(server):
        zone = server.split("%", 1)[1]
        if ip.version != 6 or not ip.is_link_local or zone != str(adapter.index):
            raise ProbeFailure("PROBE_ERROR", "unsafe_resolver", policy="foreign_zone")
    if ip.version == 6 and ip.is_link_local:
        scope = adapter.index
    reason = _policy.resolver_reason(ip, adapter)
    if reason:
        raise ProbeFailure("PROBE_ERROR", "unsafe_resolver", policy=reason)
    return ip, scope


def check_query(domain, qtype):
    if not isinstance(qtype, str) or qtype.upper() not in _dnswire.QTYPES:
        raise ProbeFailure("PROBE_ERROR", "unsupported_qtype")
    try:
        wire, labels = _dnswire.encode_name(domain)
    except ValueError:
        raise ProbeFailure("PROBE_ERROR", "invalid_domain")
    return wire, labels, qtype.upper()


def _new_id() -> int:
    return secrets.randbelow(0x10000)


def _record(run: _core.Run, reply: _dnswire.Reply, prefix: str = "") -> None:
    d = run.details
    d[prefix + "rcode"] = reply.rcode
    d[prefix + "answers"] = reply.answers[:_dnswire.MAX_ANSWERS_REPORTED]
    d[prefix + "ttl"] = reply.ttl
    d[prefix + "cnames"] = reply.cnames
    if reply.ignored_records:
        d[prefix + "ignored_records"] = reply.ignored_records
    if not reply.question_echoed:
        d[prefix + "question_echoed"] = False


def _udp(run, ip, source, scope, wire, labels, qtype_num, started):
    qid = _new_id()
    query = _dnswire.build_query(qid, wire, qtype_num)
    clock = _core.backend.clock
    sock = run.open(ip, source, scope, socket.SOCK_DGRAM)
    try:
        sock.settimeout(run.deadline.left("dns_udp"))
        try:
            sock.connect(_tcp.sockaddr(ip, DNS_PORT, scope))   # no packet for UDP
        except OSError as exc:
            raise ProbeFailure(_core.classify_oserror(exc, "connect"), "udp_connect_failed",
                               error=_core.error_name(exc))
        run.confirm_source(sock, source)                     # before anything is sent
        run.sent = True
        try:
            sock.send(query)
        except OSError as exc:
            raise ProbeFailure(_core.classify_oserror(exc, "udp"), "udp_send_failed",
                               sent=True, error=_core.error_name(exc))
        ignored = 0
        while True:
            sock.settimeout(run.deadline.left("dns_udp"))
            try:
                data = sock.recv(65535)
            except OSError as exc:
                outcome = _core.classify_oserror(exc, "udp")
                raise ProbeFailure(outcome, "udp_receive_failed", sent=True,
                                   latency_ms=None if outcome == "TIMEOUT" else
                                   round((clock() - started) * 1000.0, 3),
                                   error=_core.error_name(exc), stage="dns_udp",
                                   ignored_datagrams=ignored)
            elapsed = round((clock() - started) * 1000.0, 3)
            try:
                reply = _dnswire.parse_reply(data, qid, labels, qtype_num)
            except _dnswire.Mismatch:
                ignored += 1                     # late, spoofed or unrelated datagram
                if ignored > MAX_IGNORED:
                    raise ProbeFailure("UNEXPECTED_RESPONSE", "too_many_mismatched_replies",
                                       sent=True, latency_ms=elapsed)
                continue
            except _dnswire.Malformed as exc:
                raise ProbeFailure("UNEXPECTED_RESPONSE", "malformed_reply", sent=True,
                                   latency_ms=elapsed, malformed=str(exc), stage="dns_udp")
            if ignored:
                run.details["ignored_datagrams"] = ignored
            return reply, elapsed
    finally:
        _core.close_quietly(sock)


def _recv_exact(run, sock, size: int, stage: str) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        sock.settimeout(run.deadline.left(stage))
        try:
            chunk = sock.recv(size - len(chunks))
        except OSError as exc:
            raise ProbeFailure(_core.classify_oserror(exc, "exchange"), stage + "_receive_failed",
                               sent=True, error=_core.error_name(exc), stage=stage)
        if not chunk:
            raise ProbeFailure("UNEXPECTED_RESPONSE", "connection_closed", sent=True, stage=stage)
        chunks += chunk
    return bytes(chunks)


def _tcp_query(run, ip, source, scope, wire, labels, qtype_num, started):
    qid = _new_id()
    query = _dnswire.build_query(qid, wire, qtype_num)
    clock = _core.backend.clock
    sock = run.open(ip, source, scope, socket.SOCK_STREAM)
    try:
        run.details["tcp_connect_ms"] = _tcp.connect(run, sock, ip, DNS_PORT, source, scope,
                                                     "dns_tcp")
        sock.settimeout(run.deadline.left("dns_tcp"))
        try:
            sock.sendall(struct.pack("!H", len(query)) + query)
        except OSError as exc:
            raise ProbeFailure(_core.classify_oserror(exc, "exchange"), "tcp_send_failed",
                               sent=True, error=_core.error_name(exc), stage="dns_tcp")
        size = struct.unpack("!H", _recv_exact(run, sock, 2, "dns_tcp"))[0]
        if size < 12:
            raise ProbeFailure("UNEXPECTED_RESPONSE", "malformed_reply", sent=True,
                               malformed="tcp_length", stage="dns_tcp")
        data = _recv_exact(run, sock, size, "dns_tcp")
        elapsed = round((clock() - started) * 1000.0, 3)
        try:
            reply = _dnswire.parse_reply(data, qid, labels, qtype_num)
        except (_dnswire.Mismatch, _dnswire.Malformed) as exc:
            raise ProbeFailure("UNEXPECTED_RESPONSE", "malformed_reply", sent=True,
                               latency_ms=elapsed, malformed=str(exc), stage="dns_tcp")
        if reply.truncated:
            raise ProbeFailure("UNEXPECTED_RESPONSE", "truncated_over_tcp", sent=True,
                               latency_ms=elapsed, stage="dns_tcp")
        return reply, elapsed
    finally:
        _core.close_quietly(sock)


def resolve(run: _core.Run, ip, scope: int, wire: bytes, labels, qtype: str,
            prefix: str = "") -> tuple[str, float | None, _dnswire.Reply]:
    """Query resolver ip within run. Returns (outcome, latency_ms, reply).

    Raises ProbeFailure for transport problems; DNS-level failures are returned.
    """
    source, scope_out = run.plan(ip)
    scope = scope or scope_out
    qtype_num = _dnswire.QTYPES[qtype]
    started = _core.backend.clock()
    reply, elapsed = _udp(run, ip, source, scope, wire, labels, qtype_num, started)
    run.details[prefix + "tcp_fallback"] = False
    if reply.truncated:
        run.details[prefix + "tcp_fallback"] = True
        run.details[prefix + "udp_ms"] = elapsed
        reply, elapsed = _tcp_query(run, ip, source, scope, wire, labels, qtype_num, started)
    _record(run, reply, prefix)
    if reply.rcode != "NOERROR":
        run.details[prefix + "dns_reason"] = _RCODE_REASON.get(reply.rcode, "rcode")
        return "DNS_FAILURE", elapsed, reply
    if not reply.answers:
        run.details[prefix + "dns_reason"] = "nodata"
        return "DNS_FAILURE", elapsed, reply
    return "SUCCESS", elapsed, reply


def dns(adapter, server: str, domain: str, qtype: str = "A", timeout: float = 1.8) -> Result:
    """Ask resolver `server` for `domain` (A or AAAA) directly over adapter."""

    def body(run: _core.Run) -> Result:
        ip, scope = resolver_target(adapter, server)
        wire, labels, kind = check_query(domain, qtype)
        run.details.update(destination=str(ip), port=DNS_PORT, server=str(ip),
                           domain=_dnswire.display_name(labels), qtype=kind,
                           tcp_fallback=False, rcode=None, answers=[], ttl=None)
        outcome, latency, _reply = resolve(run, ip, scope, wire, labels, kind)
        reason = run.details.get("dns_reason")
        return run.finish(outcome, latency, reason)

    return _core.guarded("dns", adapter, timeout, 1.8, body)
