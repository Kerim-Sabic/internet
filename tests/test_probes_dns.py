"""DNS wire format and the adapter-bound DNS probe (offline)."""
from __future__ import annotations

import dataclasses
import ipaddress
import json
import random
import socket
import struct

import pytest

from app.probes import _dnswire as w
from app.probes import dns
from tests.test_probes_fakes import ETH, PUBLIC4, WIFI, Timeout, install, oserror

NAME, LABELS = w.encode_name("probe.vera-noc.net")
A, AAAA, CNAME = 1, 28, 5


def query(qid=0x1234, name=NAME, qtype=A):
    return w.build_query(qid, name, qtype)


def a_rr(ip, owner=NAME, ttl=300):
    return w.rr(owner, A, ipaddress.IPv4Address(ip).packed, ttl)


# ================================================================== wire format
def test_encode_name_normalises_and_bounds():
    wire, labels = w.encode_name("Probe.VERA-noc.NET.")
    assert labels == (b"probe", b"vera-noc", b"net")
    assert wire == b"\x05probe\x08vera-noc\x03net\x00"
    _, idn = w.encode_name("bücher.example.org")
    assert idn[0] == b"xn--bcher-kva"
    for bad in ("", ".", "a..b", ".a.b", "a" * 64 + ".net", ("a" * 60 + ".") * 5 + "net",
                "exa mple.net", "bad/char.net", None, 5):
        with pytest.raises(ValueError):
            w.encode_name(bad)


def test_query_header_has_rd_and_one_question():
    q = query(0xBEEF)
    qid, flags, qd, an, ns, ar = struct.unpack_from("!HHHHHH", q)
    assert (qid, flags, qd, an, ns, ar) == (0xBEEF, 0x0100, 1, 0, 0, 0)
    assert q[12:] == NAME + b"\x00\x01\x00\x01"


def test_parse_a_answer_with_compression_and_ttl():
    q = query()
    msg = w.build_reply(q, answers=[a_rr("1.1.1.1", b"\xc0\x0c", 120),
                                    a_rr("1.0.0.1", b"\xc0\x0c", 60)])
    r = w.parse_reply(msg, 0x1234, LABELS, A)
    assert r.rcode == "NOERROR" and r.answers == ["1.1.1.1", "1.0.0.1"] and r.ttl == 60
    assert r.recursion_available


def test_parse_aaaa():
    q = query(qtype=AAAA)
    rd = ipaddress.IPv6Address("2606:4700:4700::1111").packed
    msg = w.build_reply(q, answers=[w.rr(b"\xc0\x0c", AAAA, rd, 30)])
    assert w.parse_reply(msg, 0x1234, LABELS, AAAA).answers == ["2606:4700:4700::1111"]


def test_cname_chain_followed_and_unrelated_records_ignored():
    q = query()
    target, _ = w.encode_name("edge.cdn-host.net")
    rogue, _ = w.encode_name("bank.other.net")
    msg = w.build_reply(q, answers=[
        w.rr(b"\xc0\x0c", CNAME, target, 600),
        w.rr(target, A, ipaddress.IPv4Address("1.1.1.1").packed, 45),
        w.rr(rogue, A, ipaddress.IPv4Address("9.9.9.9").packed, 900),   # poisoning attempt
    ])
    r = w.parse_reply(msg, 0x1234, LABELS, A)
    assert r.answers == ["1.1.1.1"] and r.cnames == 1 and r.ttl == 45
    assert r.ignored_records == 1


def test_ttl_with_high_bit_is_zero():
    msg = w.build_reply(query(), answers=[a_rr("1.1.1.1", b"\xc0\x0c", 0x80000010)])
    assert w.parse_reply(msg, 0x1234, LABELS, A).ttl == 0


@pytest.mark.parametrize("rcode,name", [(2, "SERVFAIL"), (3, "NXDOMAIN"), (5, "REFUSED"),
                                        (1, "FORMERR"), (4, "NOTIMP"), (9, "RCODE9")])
def test_rcodes(rcode, name):
    r = w.parse_reply(w.build_reply(query(), rcode=rcode), 0x1234, LABELS, A)
    assert r.rcode == name and r.answers == []


def test_error_without_question_is_accepted_but_flagged():
    msg = w.build_reply(query(), rcode=5, question=b"")
    r = w.parse_reply(msg, 0x1234, LABELS, A)
    assert r.rcode == "REFUSED" and r.question_echoed is False
    with pytest.raises(w.Mismatch):           # NOERROR without the question is not ours
        w.parse_reply(w.build_reply(query(), question=b""), 0x1234, LABELS, A)


def test_truncated_flag_returned_without_parsing_answers():
    msg = w.build_reply(query(), tc=True) + b"\xc0"      # garbage after the question
    assert w.parse_reply(msg, 0x1234, LABELS, A).truncated


@pytest.mark.parametrize("mutate", [
    lambda m: struct.pack("!H", 0x9999) + m[2:],                       # wrong ID
    lambda m: m[:2] + struct.pack("!H", 0x0100) + m[4:],               # QR=0 (a query)
    lambda m: m[:12] + w.encode_name("other.vera-noc.net")[0] + m[12 + len(NAME):],
    lambda m: m[:12 + len(NAME)] + b"\x00\x1c" + m[14 + len(NAME):],   # other qtype
    lambda m: m[:12 + len(NAME) + 2] + b"\x00\x03" + m[16 + len(NAME):],   # class CH
    lambda m: m[:4] + b"\x00\x02" + m[6:],                             # two questions
])
def test_not_our_reply_is_mismatch(mutate):
    msg = w.build_reply(query(), answers=[a_rr("1.1.1.1", b"\xc0\x0c")])
    with pytest.raises(w.Mismatch):
        w.parse_reply(mutate(msg), 0x1234, LABELS, A)


def test_question_case_insensitive_match():
    upper = w.build_query(0x1234, b"\x05PROBE\x08VERA-NOC\x03NET\x00", A)
    msg = w.build_reply(upper, answers=[a_rr("1.1.1.1", b"\xc0\x0c")])
    assert w.parse_reply(msg, 0x1234, LABELS, A).answers == ["1.1.1.1"]


def _with_answer_owner(owner: bytes, rdata=b"\x01\x01\x01\x01", rtype=A):
    return w.build_reply(query(), answers=[w.rr(owner, rtype, rdata)])


@pytest.mark.parametrize("build,reason", [
    (lambda: b"\x12\x34\x81", "short_message"),
    (lambda: _with_answer_owner(b"\xc0\x0c")[:-2], "rdata_out_of_bounds"),
    (lambda: _with_answer_owner(b"\xc0\x0c")[:-12], "record_out_of_bounds"),
    (lambda: _with_answer_owner(b"\xc0\xff"), "pointer_not_backwards"),        # forward
    (lambda: _with_answer_owner(b"\xc0\x05"), "pointer_not_backwards"),        # into header
    (lambda: _with_answer_owner(b"\x40abc\x00"), "bad_label_type"),
    (lambda: _with_answer_owner(b"\x80abc\x00"), "bad_label_type"),
    (lambda: _with_answer_owner(b"\xc0\x0c", b"\x01\x01\x01"), "address_length"),
    (lambda: _with_answer_owner(b"\x3fabc"), "label_out_of_bounds"),
    (lambda: w.build_reply(query())[:2] + b"\xf9\x80" + w.build_reply(query())[4:],
     "bad_opcode"),
])
def test_malformed_replies(build, reason):
    with pytest.raises(w.Malformed) as info:
        w.parse_reply(build(), 0x1234, LABELS, A)
    assert str(info.value) == reason


def test_self_and_segment_pointer_loops_terminate():
    base = w.build_reply(query())
    pos = len(base)
    # owner at pos: label "a" then a pointer back to pos (its own segment) -> loop
    loop = base + b"\x01a" + struct.pack("!H", 0xC000 | pos) + struct.pack("!HHIH", A, 1, 5, 4) \
        + b"\x01\x01\x01\x01"
    loop = loop[:6] + b"\x00\x01" + loop[8:]
    with pytest.raises(w.Malformed):
        w.parse_reply(loop, 0x1234, LABELS, A)
    # pointer to itself
    me = base + struct.pack("!H", 0xC000 | pos) + struct.pack("!HHIH", A, 1, 5, 4) + b"\1\1\1\1"
    me = me[:6] + b"\x00\x01" + me[8:]
    with pytest.raises(w.Malformed):
        w.parse_reply(me, 0x1234, LABELS, A)


def test_name_longer_than_255_via_pointers_rejected():
    # A TXT record's RDATA holds a chain of segments, each a 63-byte label plus a
    # backward pointer to the previous one; the next record's owner points at the last.
    head = w.build_reply(query())
    rdata_at = len(head) + 2 + 10
    segments = bytearray()
    prev = None
    for _ in range(5):
        start = rdata_at + len(segments)
        segments += b"\x3f" + b"x" * 63
        segments += struct.pack("!H", 0xC000 | prev) if prev is not None else b"\x00"
        prev = start
    txt = w.rr(b"\xc0\x0c", 16, bytes(segments))
    owner = struct.pack("!H", 0xC000 | prev)
    msg = head + txt + owner + struct.pack("!HHIH", A, 1, 5, 4) + b"\1\1\1\1"
    msg = msg[:6] + b"\x00\x02" + msg[8:]
    with pytest.raises(w.Malformed) as info:
        w.parse_reply(msg, 0x1234, LABELS, A)
    assert str(info.value) == "name_too_long"


def test_too_many_records_claimed():
    msg = bytearray(w.build_reply(query()))
    msg[6:8] = struct.pack("!H", 300)
    with pytest.raises(w.Malformed):
        w.parse_reply(bytes(msg), 0x1234, LABELS, A)


def test_cname_loop_is_bounded():
    q = query()
    a_name, _ = w.encode_name("a.vera-noc.net")
    msg = w.build_reply(q, answers=[w.rr(b"\xc0\x0c", CNAME, a_name),
                                    w.rr(a_name, CNAME, NAME)])
    r = w.parse_reply(msg, 0x1234, LABELS, A)
    assert r.answers == [] and r.cnames == 2


def test_random_mutations_never_escape_the_two_error_types():
    rng = random.Random(20261221)
    target, _ = w.encode_name("edge.cdn-host.net")
    seed = w.build_reply(query(), answers=[w.rr(b"\xc0\x0c", CNAME, target),
                                           w.rr(target, A, b"\x01\x01\x01\x01", 30)])
    for _ in range(4000):
        msg = bytearray(seed)
        for _ in range(rng.randint(1, 6)):
            op = rng.random()
            if op < 0.6 and msg:
                msg[rng.randrange(len(msg))] = rng.randrange(256)
            elif op < 0.8 and len(msg) > 12:
                del msg[rng.randrange(12, len(msg)):]
            else:
                msg.insert(rng.randrange(len(msg) + 1), rng.randrange(256))
        try:
            r = w.parse_reply(bytes(msg), 0x1234, LABELS, A)
        except (w.Malformed, w.Mismatch):
            continue
        assert all(isinstance(ipaddress.ip_address(x), ipaddress.IPv4Address) for x in r.answers)


# ================================================================== the probe
@pytest.fixture
def net(monkeypatch):
    fake = install(monkeypatch)
    fake.eof_when_empty = True
    return fake


def serve(net, reply_for, tcp_reply_for=None, delay=0.004):
    """Answer each UDP query with reply_for(query) and TCP with tcp_reply_for(query)."""
    def on_send(sock, data):
        if sock.type == socket.SOCK_DGRAM:
            items = reply_for(data)
        else:
            assert struct.unpack("!H", data[:2])[0] == len(data) - 2
            items = (tcp_reply_for or reply_for)(data[2:])
        for item in items if isinstance(items, list) else [items]:
            if isinstance(item, bytes) and sock.type == socket.SOCK_STREAM:
                item = struct.pack("!H", len(item)) + item
            sock.inbox.append(delay if isinstance(item, bytes) else item)
            sock.inbox.append(item)
    net.on_send = on_send


def ok_reply(q, *ips, ttl=300):
    return w.build_reply(q, answers=[a_rr(ip, b"\xc0\x0c", ttl) for ip in ips])


def test_dns_success_verified(net):
    serve(net, lambda q: ok_reply(q, "1.1.1.1", ttl=77))
    r = dns(ETH, "192.168.10.1", "probe.vera-noc.net")
    assert r.outcome == "SUCCESS" and r.verification == "VERIFIED"
    assert r.latency_ms == pytest.approx(4.0)
    d = r.details
    assert d["rcode"] == "NOERROR" and d["answers"] == ["1.1.1.1"] and d["ttl"] == 77
    assert d["qtype"] == "A" and d["domain"] == "probe.vera-noc.net"
    assert d["tcp_fallback"] is False and d["destination"] == "192.168.10.1"
    assert d["source"] == ETH.address and d["index"] == 11
    sock = net.sockets[0]
    assert sock.type == socket.SOCK_DGRAM and sock.opts[(0, 31)] == struct.pack("!I", 11)
    assert sock.bound == (ETH.address, 0) and sock.peer == ("192.168.10.1", 53)
    assert sock.closed
    json.dumps(d)


def test_query_ids_are_random(net):
    seen = set()
    serve(net, lambda q: (seen.add(q[:2]), ok_reply(q, "1.1.1.1"))[1])
    for _ in range(8):
        dns(ETH, PUBLIC4, "probe.vera-noc.net")
    assert len(seen) > 4


def test_aaaa_query(net):
    rd = ipaddress.IPv6Address("2606:4700:4700::1111").packed
    serve(net, lambda q: w.build_reply(q, answers=[w.rr(b"\xc0\x0c", AAAA, rd, 20)]))
    r = dns(ETH, PUBLIC4, "probe.vera-noc.net", "aaaa")
    assert r.outcome == "SUCCESS" and r.details["answers"] == ["2606:4700:4700::1111"]
    assert r.details["qtype"] == "AAAA"


@pytest.mark.parametrize("rcode,reason", [(3, "nxdomain"), (2, "servfail"), (5, "refused"),
                                          (1, "formerr")])
def test_dns_rcode_failures_are_verified(net, rcode, reason):
    serve(net, lambda q: w.build_reply(q, rcode=rcode))
    r = dns(ETH, PUBLIC4, "probe.vera-noc.net")
    assert r.outcome == "DNS_FAILURE" and r.verification == "VERIFIED"
    assert r.details["reason"] == reason and r.latency_ms is not None


def test_nodata_is_failure(net):
    serve(net, lambda q: w.build_reply(q))
    r = dns(ETH, PUBLIC4, "probe.vera-noc.net")
    assert r.outcome == "DNS_FAILURE" and r.details["reason"] == "nodata"
    assert r.details["rcode"] == "NOERROR"


def test_malformed_reply_is_unexpected_response(net):
    serve(net, lambda q: w.build_reply(q, answers=[w.rr(b"\xc0\x0c", A, b"\1\1\1")]))
    r = dns(ETH, PUBLIC4, "probe.vera-noc.net")
    assert r.outcome == "UNEXPECTED_RESPONSE" and r.details["malformed"] == "address_length"


def test_spoofed_and_late_datagrams_are_ignored(net):
    def reply(q):
        wrong_id = struct.pack("!H", (struct.unpack("!H", q[:2])[0] + 1) & 0xFFFF) + q[2:]
        other_q = w.build_query(struct.unpack("!H", q[:2])[0],
                                w.encode_name("evil.vera-noc.net")[0], A)
        return [ok_reply(wrong_id, "6.6.6.6"), ok_reply(other_q, "6.6.6.6"),
                ok_reply(q, "1.1.1.1")]
    serve(net, reply)
    r = dns(ETH, PUBLIC4, "probe.vera-noc.net")
    assert r.outcome == "SUCCESS" and r.details["answers"] == ["1.1.1.1"]
    assert r.details["ignored_datagrams"] == 2


def test_only_spoofed_replies_end_in_verified_timeout(net):
    def reply(q):
        wrong = struct.pack("!H", (struct.unpack("!H", q[:2])[0] + 7) & 0xFFFF) + q[2:]
        return [ok_reply(wrong, "6.6.6.6")]
    serve(net, reply)
    r = dns(ETH, PUBLIC4, "probe.vera-noc.net", timeout=1.8)
    assert r.outcome == "TIMEOUT" and r.verification == "VERIFIED" and r.latency_ms is None


def test_shared_deadline_shrinks_each_wait(net):
    def reply(q):
        wrong = struct.pack("!H", (struct.unpack("!H", q[:2])[0] + 1) & 0xFFFF) + q[2:]
        return [1.0, ok_reply(wrong, "6.6.6.6"), ok_reply(q, "1.1.1.1")]
    net.on_send = lambda sock, data: sock.inbox.extend(reply(data))
    r = dns(ETH, PUBLIC4, "probe.vera-noc.net", timeout=1.8)
    assert r.outcome == "SUCCESS"
    waits = net.sockets[0].timeouts
    assert waits[0] == pytest.approx(1.8) and waits[-1] == pytest.approx(0.8)


def test_port_unreachable_is_connection_refused(net):
    net.on_send = lambda sock, data: sock.inbox.append(oserror(10054))
    r = dns(ETH, PUBLIC4, "probe.vera-noc.net")
    assert r.outcome == "CONNECTION_REFUSED" and r.verification == "VERIFIED"


def test_truncated_udp_falls_back_to_tcp_with_same_binding(net):
    def tcp_reply(q):
        msg = struct.pack("!H", len(ok_reply(q, "1.1.1.1", "1.0.0.1")))
        full = msg + ok_reply(q, "1.1.1.1", "1.0.0.1")
        return [bytes([b]) for b in full]          # arrives one byte at a time

    def on_send(sock, data):
        if sock.type == socket.SOCK_DGRAM:
            sock.inbox.extend([0.003, w.build_reply(data, tc=True)])
        else:
            sock.inbox.extend([0.002] + tcp_reply(data[2:]))
    net.on_send = on_send
    r = dns(ETH, PUBLIC4, "probe.vera-noc.net")
    assert r.outcome == "SUCCESS" and r.verification == "VERIFIED"
    assert r.details["tcp_fallback"] is True and r.details["answers"] == ["1.1.1.1", "1.0.0.1"]
    assert r.details["udp_ms"] == pytest.approx(3.0)
    udp, tcp_sock = net.sockets
    assert tcp_sock.type == socket.SOCK_STREAM
    assert tcp_sock.opts[(0, 31)] == struct.pack("!I", 11) and tcp_sock.bound[0] == ETH.address
    assert tcp_sock.peer == (PUBLIC4, 53)
    assert struct.unpack("!H", udp.sent[0][:2]) != struct.unpack("!H", tcp_sock.sent[0][2:4])


def test_tcp_fallback_truncated_again(net):
    def on_send(sock, data):
        payload = data if sock.type == socket.SOCK_DGRAM else data[2:]
        reply = w.build_reply(payload, tc=True)
        if sock.type == socket.SOCK_STREAM:
            reply = struct.pack("!H", len(reply)) + reply
        sock.inbox.append(reply)
    net.on_send = on_send
    r = dns(ETH, PUBLIC4, "probe.vera-noc.net")
    assert r.outcome == "UNEXPECTED_RESPONSE" and r.details["reason"] == "truncated_over_tcp"


def test_tcp_fallback_closed_early(net):
    def on_send(sock, data):
        if sock.type == socket.SOCK_DGRAM:
            sock.inbox.append(w.build_reply(data, tc=True))
        else:
            sock.inbox.append(b"\x00")             # half a length prefix then EOF
    net.on_send = on_send
    r = dns(ETH, PUBLIC4, "probe.vera-noc.net")
    assert r.outcome == "UNEXPECTED_RESPONSE" and r.details["reason"] == "connection_closed"


def test_tcp_fallback_uses_only_the_remaining_budget(net):
    def on_send(sock, data):
        if sock.type == socket.SOCK_DGRAM:
            sock.inbox.extend([1.5, w.build_reply(data, tc=True)])
        # TCP: nothing arrives
    net.on_send = on_send
    net.eof_when_empty = False
    r = dns(ETH, PUBLIC4, "probe.vera-noc.net", timeout=1.8)
    assert r.outcome == "TIMEOUT" and r.verification == "VERIFIED"
    tcp_sock = net.sockets[1]
    assert max(tcp_sock.timeouts) == pytest.approx(0.3)


def test_tcp_fallback_refused(net):
    def on_send(sock, data):
        sock.inbox.append(w.build_reply(data, tc=True))

    def on_connect(sock, addr):
        if sock.type == socket.SOCK_STREAM:
            raise oserror(10061)
    net.on_send, net.on_connect = on_send, on_connect
    r = dns(ETH, PUBLIC4, "probe.vera-noc.net")
    assert r.outcome == "CONNECTION_REFUSED" and r.details["tcp_fallback"] is True


def test_tcp_fallback_binding_failure_fails_closed(net):
    def on_send(sock, data):
        sock.inbox.append(w.build_reply(data, tc=True))

    def hook(sock, level, option, value):
        if sock.type == socket.SOCK_STREAM and option == 31:
            raise oserror(10022)
    net.on_send, net.setsockopt_hook = on_send, hook
    r = dns(ETH, PUBLIC4, "probe.vera-noc.net")
    assert r.outcome == "PROBE_ERROR" and r.verification == "UNVERIFIED"
    assert r.details["observed_outcome"] == "INTERFACE_UNAVAILABLE"


def test_effective_source_checked_before_sending(net):
    net.effective_source = "192.168.10.99"
    r = dns(ETH, PUBLIC4, "probe.vera-noc.net")
    assert r.outcome == "PROBE_ERROR" and r.details["reason"] == "effective_source_mismatch"
    assert net.sockets[0].sent == []          # nothing left the socket


# ------------------------------------------------------------------ resolver policy
@pytest.mark.parametrize("server,reason", [
    ("127.0.0.1", "unsafe_resolver"), ("0.0.0.0", "unsafe_resolver"),
    ("224.0.0.251", "unsafe_resolver"), ("10.9.9.9", "unsafe_resolver"),
    ("10.20.30.1", "unsafe_resolver"),            # Wi-Fi's router, not Ethernet's
    ("::1", "unsafe_resolver"), ("::ffff:1.1.1.1", "unsafe_resolver"),
    ("fe80::1%17", "unsafe_resolver"),             # zone of another adapter
    ("dns.vera-noc.net", "resolver_not_ip_literal"), ("", "resolver_not_ip_literal"),
    (None, "resolver_not_ip_literal"),
])
def test_resolver_policy(net, server, reason):
    r = dns(ETH, server, "probe.vera-noc.net")
    assert r.outcome == "PROBE_ERROR" and r.details["reason"] == reason
    assert not net.sockets


def test_configured_ipv6_ula_resolver_uses_ula_source(net):
    serve(net, lambda q: ok_reply(q, "1.1.1.1"))
    r = dns(WIFI, "fd00:20::1", "probe.vera-noc.net")
    assert r.outcome == "SUCCESS" and r.verification == "VERIFIED"
    sock = net.sockets[0]
    assert sock.family == socket.AF_INET6 and sock.bound == ("fd00:20::40", 0, 0, 0)
    assert sock.opts[(41, 31)] == struct.pack("=I", 17)


def test_configured_link_local_resolver_uses_adapter_scope(net):
    eth = dataclasses.replace(ETH, dns=("fe80::1",))
    serve(net, lambda q: ok_reply(q, "1.1.1.1"))
    r = dns(eth, "fe80::1%11", "probe.vera-noc.net")
    assert r.outcome == "SUCCESS"
    sock = net.sockets[0]
    assert sock.bound == ("fe80::11", 0, 0, 11) and sock.peer == ("fe80::1", 53, 0, 11)


@pytest.mark.parametrize("domain,qtype", [("bad..name", "A"), ("", "A"), ("ok.net", "MX"),
                                          ("ok.net", None)])
def test_invalid_queries_send_nothing(net, domain, qtype):
    r = dns(ETH, PUBLIC4, domain, qtype)
    assert r.outcome == "PROBE_ERROR" and not net.sockets


def test_link_local_source_from_native_ipv6_link_local_key(net):
    eth = dataclasses.replace(ETH, dns=("fe80::1",), details={
        "ipv6": ["2a0a:aaaa:10::20"], "ipv6_link_local": ["fe80::abcd%11"]})
    serve(net, lambda q: ok_reply(q, "1.1.1.1"))
    r = dns(eth, "fe80::1", "probe.vera-noc.net")
    assert r.outcome == "SUCCESS"
    assert net.sockets[0].bound == ("fe80::abcd", 0, 0, 11)


def test_dual_paths_use_their_own_resolvers_and_bindings(net):
    serve(net, lambda q: ok_reply(q, "1.1.1.1"))
    a = dns(ETH, "192.168.10.1", "probe.vera-noc.net")
    b = dns(WIFI, "10.20.30.1", "probe.vera-noc.net")
    assert a.verification == b.verification == "VERIFIED"
    assert net.sockets[0].bound[0] == ETH.address and net.sockets[1].bound[0] == WIFI.address
    assert net.sockets[1].opts[(0, 31)] == struct.pack("!I", 17)


def test_route_change_during_query_is_unknown(net):
    serve(net, lambda q: ok_reply(q, "1.1.1.1"))
    calls = []

    def route(ad, dst, src):
        calls.append(1)
        if len(calls) > 1:
            return {"ok": False, "reason": "no_route"}
        return {"ok": True, "index": ad.index, "source": src, "next_hop": ad.gateway}
    net.route_fn = route
    r = dns(ETH, PUBLIC4, "probe.vera-noc.net")
    assert r.outcome == "PROBE_ERROR" and r.details["observed_outcome"] == "SUCCESS"


def test_recv_timeout_exception_type(net):
    # The fake raises a socket.timeout subclass; make sure it is the class the code catches.
    assert issubclass(Timeout, OSError)
