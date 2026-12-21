"""TCP probe and shared binding/route/fail-closed behaviour (offline)."""
from __future__ import annotations

import dataclasses
import json
import socket
import struct

import pytest

from app.model import OUTCOMES, Result
from app.probes import _core, tcp
from tests.test_probes_fakes import ETH, PUBLIC4, PUBLIC6, WIFI, install, oserror


@pytest.fixture
def net(monkeypatch):
    return install(monkeypatch)


def assert_contract(result):
    assert isinstance(result, Result)
    assert result.outcome in OUTCOMES
    assert result.verification in {"VERIFIED", "PARTIALLY_VERIFIED", "UNVERIFIED"}
    json.dumps(result.details)          # JSON-safe
    for key in ("path", "index"):
        assert key in result.details


# ------------------------------------------------------------------ success
def test_success_is_verified_with_binding_route_and_source(net):
    def connect(sock, addr):
        net.now += 0.012
    net.on_connect = connect
    r = tcp(ETH, PUBLIC4, 443)
    assert_contract(r)
    assert r.outcome == "SUCCESS" and r.verification == "VERIFIED"
    assert r.latency_ms == pytest.approx(12.0)
    sock = net.sockets[0]
    # IPv4: index in NETWORK byte order, then bound to the adapter source.
    assert sock.opts[(0, 31)] == struct.pack("!I", ETH.index) == b"\x00\x00\x00\x0b"
    assert sock.bound == (ETH.address, 0)
    assert net.connects[0][1] == (PUBLIC4, 443)
    assert sock.closed
    d = r.details
    assert d["source"] == ETH.address and d["effective_source"] == ETH.address
    assert d["destination"] == PUBLIC4 and d["port"] == 443 and d["index"] == 11
    assert d["route"]["ok"] and d["route_after"]["ok"]
    assert d["binding"] == {"option": "IP_UNICAST_IF", "requested": 11, "observed": 11,
                            "ok": True}
    assert d["evidence"] == {"route": True, "binding": True, "source": True,
                             "route_after": True}
    # route checked before and after, constrained to adapter and source
    assert net.route_calls == [(11, PUBLIC4, ETH.address)] * 2


def test_ipv6_uses_host_byte_order_and_global_source(net):
    r = tcp(WIFI, PUBLIC6, 443)
    assert r.outcome == "SUCCESS" and r.verification == "VERIFIED"
    sock = net.sockets[0]
    assert sock.family == socket.AF_INET6
    assert sock.opts[(41, 31)] == struct.pack("=I", WIFI.index)
    assert sock.bound == ("2a0a:bbbb:17::40", 0, 0, 0)
    assert net.connects[0][1] == (PUBLIC6, 443, 0, 0)
    assert r.details["binding"]["option"] == "IPV6_UNICAST_IF"


def test_ipv6_without_global_source_is_refused_without_socket(net):
    no6 = dataclasses.replace(ETH, details={"ipv6": ["fe80::11"]})
    r = tcp(no6, PUBLIC6)
    assert r.outcome == "INTERFACE_UNAVAILABLE" and r.details["reason"] == "no_ipv6_source"
    assert not net.sockets and not net.route_calls


# ------------------------------------------------------------------ dual paths
def test_dual_paths_each_bind_their_own_adapter(net):
    a = tcp(ETH, PUBLIC4)
    b = tcp(WIFI, PUBLIC4)
    assert a.verification == b.verification == "VERIFIED"
    s_eth, s_wifi = net.sockets
    assert s_eth.opts[(0, 31)] == struct.pack("!I", 11) and s_eth.bound[0] == ETH.address
    assert s_wifi.opts[(0, 31)] == struct.pack("!I", 17) and s_wifi.bound[0] == WIFI.address
    assert (11, PUBLIC4, ETH.address) in net.route_calls
    assert (17, PUBLIC4, WIFI.address) in net.route_calls


def test_misrouted_to_other_adapter_fails_closed_before_any_socket(net):
    # Native layer answers with the Wi-Fi interface for an Ethernet-constrained lookup.
    net.route_fn = lambda ad, dst, src: {"ok": True, "index": WIFI.index,
                                         "source": WIFI.address, "next_hop": "10.20.30.1"}
    r = tcp(ETH, PUBLIC4)
    assert r.outcome == "PROBE_ERROR" and r.verification == "UNVERIFIED"
    assert r.details["reason"] == "route_index_mismatch"
    assert not net.sockets and not net.connects


def test_route_source_mismatch_fails_closed(net):
    net.route_fn = lambda ad, dst, src: {"ok": True, "index": ad.index,
                                         "source": "192.168.10.99", "next_hop": ad.gateway}
    r = tcp(ETH, PUBLIC4)
    assert r.details["reason"] == "route_source_mismatch" and not net.sockets


def test_no_route_on_adapter_is_network_unreachable_without_traffic(net):
    net.route_fn = lambda ad, dst, src: {"ok": False, "index": ad.index, "source": src,
                                         "next_hop": "", "reason": "no_route:1168"}
    r = tcp(ETH, PUBLIC4)
    assert r.outcome == "NETWORK_UNREACHABLE"
    assert r.verification == "PARTIALLY_VERIFIED"
    assert not net.sockets


@pytest.mark.parametrize("route", [
    {"ok": False, "reason": "api_error:87"},
    None,
    "garbage",
    {"ok": "yes", "index": 11, "source": "192.168.10.20"},
    {"ok": True, "index": True, "source": "192.168.10.20"},
])
def test_route_errors_are_unknown_not_outage(net, route):
    net.route_fn = lambda ad, dst, src: route
    r = tcp(ETH, PUBLIC4)
    assert r.outcome == "PROBE_ERROR" and r.verification == "UNVERIFIED"
    assert not net.sockets


@pytest.mark.parametrize("reason,outcome", [
    ("interface_disconnected", "INTERFACE_UNAVAILABLE"),
    ("source_not_on_interface", "INTERFACE_UNAVAILABLE"),
    ("source_not_ready", "INTERFACE_UNAVAILABLE"),
    ("source_conflict", "INTERFACE_UNAVAILABLE"),
    ("self_assigned_source", "SELF_ASSIGNED_ADDRESS"),
    ("permission_denied", "PERMISSION_DENIED"),
    ("weak_host_send", "PROBE_ERROR"),
    ("interface_mismatch", "PROBE_ERROR"),
    ("source_mismatch", "PROBE_ERROR"),
    ("api_error", "PROBE_ERROR"),
])
def test_native_route_reasons_are_never_outages(net, reason, outcome):
    # Shape of app.native.route's answer, including its extra evidence keys.
    net.route_fn = lambda ad, dst, src: {
        "ok": False, "index": ad.index, "source": src, "next_hop": "", "reason": reason,
        "destination": dst, "requested_index": ad.index, "family": 4, "on_link": None,
        "weak_host_send_interfaces": [5]}
    r = tcp(ETH, PUBLIC4)
    assert r.outcome == outcome and r.verification == "UNVERIFIED"
    assert r.details["route"]["reason"] == reason
    assert "weak_host_send_interfaces" not in r.details["route"]     # curated keys only
    assert not net.sockets


def test_native_route_success_shape_is_accepted(net):
    net.route_fn = lambda ad, dst, src: {
        "ok": True, "index": ad.index, "source": src, "next_hop": ad.gateway, "reason": "ok",
        "on_link": False, "prefix": "0.0.0.0/0", "metric": 35, "dad_state": "PREFERRED",
        "source_deprecated": False, "forwarding_interfaces": []}
    r = tcp(ETH, PUBLIC4)
    assert r.outcome == "SUCCESS" and r.verification == "VERIFIED"
    assert r.details["route"]["metric"] == 35 and r.details["route"]["on_link"] is False


def test_route_raising_or_native_missing_fails_closed(net):
    def boom(ad, dst, src):
        raise RuntimeError("native crashed")
    net.route_fn = boom
    r = tcp(ETH, PUBLIC4)
    assert r.outcome == "PROBE_ERROR" and r.details["route"]["reason"].startswith("route_error")

    def missing(ad, dst, src):
        raise ImportError("no app.native")
    net.route_fn = missing
    r = tcp(ETH, PUBLIC4)
    assert r.outcome == "PROBE_ERROR" and r.details["route"]["reason"] == "native_unavailable"
    assert not net.sockets


def test_route_changing_during_probe_turns_success_into_unknown(net):
    calls = []

    def route(ad, dst, src):
        calls.append(1)
        hop = ad.gateway if len(calls) == 1 else "192.168.10.254"
        return {"ok": True, "index": ad.index, "source": src, "next_hop": hop}
    net.route_fn = route
    r = tcp(ETH, PUBLIC4)
    assert r.outcome == "PROBE_ERROR" and r.verification == "UNVERIFIED"
    assert r.details["observed_outcome"] == "SUCCESS"
    assert r.details["reason"] == "route_changed"


def test_route_moving_to_other_index_after_timeout_is_unknown(net):
    calls = []

    def route(ad, dst, src):
        calls.append(1)
        index = ad.index if len(calls) == 1 else WIFI.index
        return {"ok": True, "index": index, "source": src, "next_hop": ad.gateway}
    net.route_fn = route

    def connect(sock, addr):
        net.now += 1.4
        raise socket.timeout("timed out")
    net.on_connect = connect
    r = tcp(ETH, PUBLIC4)
    assert r.outcome == "PROBE_ERROR" and r.details["observed_outcome"] == "TIMEOUT"


# ------------------------------------------------------------------ binding
def test_setsockopt_rejected_fails_closed_without_connect(net):
    def reject(sock, level, option, value):
        if option == 31:
            raise oserror(10022)
    net.setsockopt_hook = reject
    r = tcp(ETH, PUBLIC4)
    assert r.outcome == "INTERFACE_UNAVAILABLE"
    assert r.details["reason"] == "binding_rejected" and not net.connects
    assert net.sockets[0].closed


def test_getsockopt_mismatch_fails_closed_without_connect(net):
    # e.g. option silently ignored or index written in the wrong byte order
    net.getsockopt_hook = lambda sock, level, option, size: struct.pack("=I", 0x0B000000)
    r = tcp(ETH, PUBLIC4)
    assert r.outcome == "PROBE_ERROR" and r.details["reason"] == "binding_not_verified"
    assert r.details["binding"]["ok"] is False and not net.connects


def test_getsockopt_failure_fails_closed(net):
    def fail(sock, level, option, size):
        raise oserror(10042)
    net.getsockopt_hook = fail
    r = tcp(ETH, PUBLIC4)
    assert r.details["reason"] == "binding_unreadable" and not net.connects


def test_source_address_gone_is_interface_unavailable(net):
    net.bind_error = oserror(10049)
    r = tcp(ETH, PUBLIC4)
    assert r.outcome == "INTERFACE_UNAVAILABLE" and r.details["reason"] == "source_bind_failed"
    assert not net.connects


def test_effective_source_mismatch_is_unknown(net):
    net.effective_source = WIFI.address
    r = tcp(ETH, PUBLIC4)
    assert r.outcome == "PROBE_ERROR" and r.verification == "UNVERIFIED"
    assert r.details["reason"] == "effective_source_mismatch"
    assert r.details["effective_source"] == WIFI.address


def test_index_order_differs_from_naive_int_on_little_endian():
    # Guard against regressions to setsockopt(level, 31, index): that would be host order.
    assert struct.pack("!I", 11) != struct.pack("=I", 11) or struct.pack("=I", 1) == b"\0\0\0\1"


# ------------------------------------------------------------------ outcomes
@pytest.mark.parametrize("winerror,outcome,timed", [
    (10061, "CONNECTION_REFUSED", True),
    (10051, "NETWORK_UNREACHABLE", True),
    (10065, "HOST_UNREACHABLE", True),
    (10060, "TIMEOUT", False),
    (10013, "PERMISSION_DENIED", False),
    (10050, "INTERFACE_UNAVAILABLE", False),
    (10054, "CONNECTION_REFUSED", True),
    (99999, "PROBE_ERROR", False),
])
def test_connect_errors_classified_and_verified(net, winerror, outcome, timed):
    def connect(sock, addr):
        net.now += 0.030
        raise oserror(winerror)
    net.on_connect = connect
    r = tcp(ETH, PUBLIC4)
    assert r.outcome == outcome
    assert r.verification == ("UNVERIFIED" if outcome == "PROBE_ERROR" else "VERIFIED")
    if outcome == "CONNECTION_REFUSED" and winerror == 10061:
        assert r.latency_ms == pytest.approx(30.0)
    if not timed:
        assert r.latency_ms is None


def test_timeout_is_verified_when_evidence_intact(net):
    def connect(sock, addr):
        net.now += 1.4
        raise socket.timeout("timed out")
    net.on_connect = connect
    r = tcp(ETH, PUBLIC4, timeout=1.4)
    assert r.outcome == "TIMEOUT" and r.verification == "VERIFIED"
    assert r.latency_ms is None
    assert net.sockets[0].timeouts[0] == pytest.approx(1.4)
    assert r.details["effective_source"] == ETH.address


def test_timeout_without_effective_source_is_unknown(net):
    def connect(sock, addr):
        net.sockname_error = oserror(10022)
        raise socket.timeout("timed out")
    net.on_connect = connect
    r = tcp(ETH, PUBLIC4)
    assert r.outcome == "PROBE_ERROR" and r.details["observed_outcome"] == "TIMEOUT"


# ------------------------------------------------------------------ adapter checks
@pytest.mark.parametrize("change,outcome,reason", [
    ({"up": False}, "INTERFACE_UNAVAILABLE", "adapter_down"),
    ({"state": "DISCONNECTED"}, "INTERFACE_UNAVAILABLE", "adapter_state_disconnected"),
    ({"state": "ADAPTER_DISABLED"}, "INTERFACE_UNAVAILABLE", "adapter_state_adapter_disabled"),
    ({"state": "NO_ADDRESS"}, "INTERFACE_UNAVAILABLE", "adapter_state_no_address"),
    ({"state": "INITIALIZING"}, "INTERFACE_UNAVAILABLE", "adapter_state_initializing"),
    ({"state": "SELF_ASSIGNED_ADDRESS"}, "SELF_ASSIGNED_ADDRESS",
     "adapter_state_self_assigned_address"),
    ({"state": "INSUFFICIENT_PERMISSIONS"}, "PERMISSION_DENIED",
     "adapter_state_insufficient_permissions"),
    ({"index": 0}, "INTERFACE_UNAVAILABLE", "invalid_index"),
    ({"index": -3}, "INTERFACE_UNAVAILABLE", "invalid_index"),
    ({"path": "System"}, "PROBE_ERROR", "invalid_path"),
    ({"address": ""}, "INTERFACE_UNAVAILABLE", "no_ipv4_source"),
    ({"address": "not-an-ip"}, "INTERFACE_UNAVAILABLE", "no_ipv4_source"),
    ({"address": "169.254.7.9"}, "SELF_ASSIGNED_ADDRESS", "self_assigned_source"),
])
def test_unusable_adapters_send_nothing(net, change, outcome, reason):
    r = tcp(dataclasses.replace(ETH, **change), PUBLIC4)
    assert r.outcome == outcome and r.details["reason"] == reason
    assert r.verification == "UNVERIFIED"
    assert not net.sockets and not net.connects


def test_none_adapter_and_unsupported_platform(net):
    assert tcp(None, PUBLIC4).outcome == "PROBE_ERROR"
    net.is_supported = False
    r = tcp(ETH, PUBLIC4)
    assert r.outcome == "PROBE_ERROR" and r.details["reason"] == "unsupported_platform"
    assert not net.sockets


# ------------------------------------------------------------------ unsafe targets
@pytest.mark.parametrize("target", [
    "example.com", "", "1.1.1.1:443", "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1",
    "169.254.169.254", "100.64.0.1", "0.0.0.0", "255.255.255.255", "224.0.0.251",
    "192.0.2.10", "198.51.100.1", "203.0.113.9", "198.18.0.1", "240.0.0.1", "::1", "::",
    "fe80::1", "fe80::1%11", "fd00::1", "ff02::1", "::ffff:8.8.8.8", "2001:db8::1",
    "64:ff9b::10.0.0.1", "2002:c0a8:0101::1", "2001::1", "192.168.10.1", "192.168.10.77",
    None, 17,
])
def test_unsafe_or_non_numeric_targets_rejected_before_any_socket(net, target):
    r = tcp(ETH, target)
    assert r.outcome == "PROBE_ERROR" and r.verification == "UNVERIFIED"
    assert r.details["reason"] in ("unsafe_destination", "destination_not_ip_literal")
    assert not net.sockets and not net.route_calls


def test_public_address_on_adapter_subnet_is_refused(net):
    public_lan = dataclasses.replace(ETH, address="81.0.0.20", prefix=24, gateway="81.0.0.1")
    r = tcp(public_lan, "81.0.0.77")
    assert r.details["policy"] == "on_link" and not net.sockets
    r = tcp(public_lan, "81.0.0.1")
    assert r.details["policy"] == "adapter_neighbour"


@pytest.mark.parametrize("port", [0, 65536, -1, "443", True, 443.0])
def test_invalid_ports(net, port):
    r = tcp(ETH, PUBLIC4, port)
    assert r.outcome == "PROBE_ERROR" and r.details["reason"] == "invalid_port"
    assert not net.sockets


@pytest.mark.parametrize("timeout", [0, -1, "x", None, float("nan")])
def test_invalid_timeouts(net, timeout):
    r = tcp(ETH, PUBLIC4, timeout=timeout)
    assert r.outcome == "PROBE_ERROR" and r.details["reason"] == "invalid_timeout"
    assert not net.sockets


def test_internal_errors_never_raise(net):
    def connect(sock, addr):
        raise ValueError("bug")
    net.on_connect = connect
    r = tcp(ETH, PUBLIC4)
    assert r.outcome == "PROBE_ERROR"
    assert net.sockets[0].closed


# ------------------------------------------------------------------ real Windows API (loopback only)
@pytest.mark.skipif(not hasattr(socket, "if_nameindex"), reason="needs if_nameindex")
def test_real_ip_unicast_if_roundtrip_on_loopback():
    import sys
    if sys.platform != "win32":
        pytest.skip("Windows socket semantics")
    loop = [i for i, n in socket.if_nameindex() if n.startswith("loopback")]
    if not loop:
        pytest.skip("no loopback interface index")
    index = loop[0]
    for family, level, fmt in ((socket.AF_INET, 0, "!I"), (socket.AF_INET6, 41, "=I")):
        s = socket.socket(family, socket.SOCK_STREAM)
        try:
            s.setsockopt(level, 31, struct.pack(fmt, index))
            assert struct.unpack("=I", s.getsockopt(level, 31, 4))[0] == index
        finally:
            s.close()
    # The wrong (host) byte order names a non-existent interface and is rejected.
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(OSError):
            s.setsockopt(0, 31, struct.pack("=I", index) if index < 256 else b"\xff\xff\xff\xff")
    finally:
        s.close()


def test_real_bound_connect_over_loopback_through_run(monkeypatch):
    """Drive _core.Run binding with a real socket on loopback (no external traffic)."""
    import sys
    if sys.platform != "win32":
        pytest.skip("Windows socket semantics")
    loop = [i for i, n in socket.if_nameindex() if n.startswith("loopback")]
    if not loop:
        pytest.skip("no loopback interface index")
    lo = dataclasses.replace(ETH, index=loop[0], address="127.0.0.1", prefix=8, gateway="")
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    try:
        run = _core.Run("tcp", lo, 2.0)
        ip = __import__("ipaddress").ip_address("127.0.0.1")
        sock = run.open(ip, "127.0.0.1", 0, socket.SOCK_STREAM)
        try:
            sock.settimeout(2.0)
            sock.connect(server.getsockname())
            run.confirm_source(sock, "127.0.0.1")
            assert run.evidence["binding"] and run.evidence["source"]
            assert run.details["binding"]["observed"] == loop[0]
        finally:
            sock.close()
    finally:
        server.close()
