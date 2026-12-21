"""HTTPS probe: URL policy, DNS-rebinding guard, real TLS over an in-process socket pair.

The TLS server runs in a thread on one end of socket.socketpair(); the probe's
"connected" socket is the other end, so certificates, SNI, hostname checks and
HTTP parsing are exercised for real without any network traffic.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import ipaddress
import pathlib
import socket
import ssl
import struct
import tempfile
import threading
import time

import pytest

from app.probes import _dnswire as w
from app.probes import https
from tests.test_probes_fakes import ETH, PUBLIC4, PUBLIC6, FakeBackend, FakeSocket, install

crypto = pytest.importorskip("cryptography")
from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID  # noqa: E402

HOST = "check.vera-noc.net"
URL = f"https://{HOST}/generate_204"


# ------------------------------------------------------------------ test PKI
def _name(cn):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "VERA NOC tests")])


def _ca(cn):
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.timezone.utc)
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    cert = (x509.CertificateBuilder().subject_name(_name(cn)).issuer_name(_name(cn))
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False,
                                         False), critical=True)
            .add_extension(ski, critical=False)
            .sign(key, hashes.SHA256()))
    return key, cert


def _leaf(ca, host, days_from=-1, days_to=90):
    ca_key, ca_cert = ca
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(_name(host))
            .issuer_name(ca_cert.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now + dt.timedelta(days=days_from))
            .not_valid_after(now + dt.timedelta(days=days_to))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False,
                                         False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
                           critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                           critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
                ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    return key, cert


def _write(directory, name, key, cert):
    cert_path = directory / f"{name}.pem"
    key_path = directory / f"{name}.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                           serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return str(cert_path), str(key_path)


@pytest.fixture(scope="module")
def pki():
    # Own temporary directory (not tmp_path_factory) so the fixture does not depend on
    # the shared pytest temp root being writable.
    holder = tempfile.TemporaryDirectory(prefix="vera-probes-pki-")
    d = pathlib.Path(holder.name)
    ca = _ca("VERA NOC test root")
    rogue = _ca("Untrusted root")
    paths = {"ca": _write(d, "ca", *ca)[0]}
    paths["good"] = _write(d, "good", *_leaf(ca, HOST))
    paths["other"] = _write(d, "other", *_leaf(ca, "other.vera-noc.net"))
    paths["expired"] = _write(d, "expired", *_leaf(ca, HOST, -400, -10))
    paths["rogue"] = _write(d, "rogue", *_leaf(rogue, HOST))
    yield paths
    holder.cleanup()


# ------------------------------------------------------------------ in-process TLS server
class TlsServer:
    def __init__(self, cert, key, response=b"HTTP/1.1 204 No Content\r\n\r\n",
                 mode="respond", chunks=None):
        self.client, self.server = socket.socketpair()
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(cert, key)
        self.ctx.set_alpn_protocols(["http/1.1"])
        self.sni = []
        self.ctx.sni_callback = lambda obj, name, ctx: self.sni.append(name)
        self.response = response
        self.chunks = chunks
        self.mode = mode
        self.request = b""
        self.error = None
        self.release = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        sock = self.server
        sock.settimeout(10)
        tls = None
        try:
            if self.mode == "close_now":
                return
            tls = self.ctx.wrap_socket(sock, server_side=True)
            while b"\r\n\r\n" not in self.request:
                data = tls.recv(4096)
                if not data:
                    return
                self.request += data
            if self.mode == "hang":
                self.release.wait(10)
                return
            for piece in self.chunks or [self.response]:
                tls.sendall(piece)
            try:
                tls.unwrap()
            except (OSError, ssl.SSLError):
                pass
        except (OSError, ssl.SSLError) as exc:
            self.error = exc
        finally:
            if tls is not None:
                tls.close()
            sock.close()

    def stop(self):
        self.release.set()
        try:
            self.client.close()
        except OSError:
            pass
        self.thread.join(10)
        assert not self.thread.is_alive()


class PairSocket(FakeSocket):
    """Fake binding semantics, real bytes over the socket pair."""

    def __init__(self, net, family, kind, real):
        super().__init__(net, family, kind)
        self.real = real

    def connect(self, address):
        super().connect(address)

    def settimeout(self, value):
        super().settimeout(value)
        self.real.settimeout(value)

    def sendall(self, data):
        self.sent.append(bytes(data))
        self.real.sendall(data)

    def recv(self, size):
        return self.real.recv(size)


class TlsBackend(FakeBackend):
    def __init__(self, server: TlsServer | None, cafile: str):
        super().__init__()
        self.server = server
        self.cafile = cafile
        self.dns_answers = [PUBLIC4]
        self.dns_rcode = 0
        self.stream_sockets = []

        def on_send(sock, data):
            if sock.type != socket.SOCK_DGRAM:
                return
            qtype = struct.unpack("!H", data[-4:-2])[0]
            rrs = []
            for ip in self.dns_answers:
                packed = ipaddress.ip_address(ip).packed
                rrs.append(w.rr(b"\xc0\x0c", 1 if len(packed) == 4 else 28, packed, 60))
            rrs = [r for r in rrs if struct.unpack("!H", r[2:4])[0] == qtype]
            sock.inbox.append(w.build_reply(data, rcode=self.dns_rcode, answers=rrs))
        self.on_send = on_send

    def clock(self):
        return time.monotonic()

    def socket(self, family, kind):
        if kind == socket.SOCK_DGRAM or self.server is None:
            return super().socket(family, kind)
        sock = PairSocket(self, family, kind, self.server.client)
        self.sockets.append(sock)
        self.stream_sockets.append(sock)
        return sock

    def ssl_context(self):
        return ssl.create_default_context(cafile=self.cafile)


@pytest.fixture
def tls(monkeypatch, pki):
    made = []

    def start(leaf="good", **kwargs):
        server = TlsServer(*pki[leaf], **kwargs) if leaf else None
        net = TlsBackend(server, pki["ca"])
        from app.probes import _core
        monkeypatch.setattr(_core, "backend", net)
        made.append(server)
        return net, server
    yield start
    for server in made:
        if server:
            server.stop()


# ------------------------------------------------------------------ success paths
def test_https_204_success_verified_with_stage_timings(tls):
    net, server = tls()
    r = https(ETH, "192.168.10.1", URL)
    server.stop()
    assert r.outcome == "SUCCESS" and r.verification == "VERIFIED", r.details
    d = r.details
    for key in ("dns_ms", "tcp_ms", "tls_ms", "ttfb_ms"):
        assert isinstance(d[key], float) and d[key] >= 0
    assert r.latency_ms >= d["tls_ms"]
    assert d["status"] == 204 and d["destination"] == PUBLIC4 and d["port"] == 443
    assert d["host"] == HOST and d["dns_answers"] == [PUBLIC4] and d["dns_rcode"] == "NOERROR"
    cert = d["certificate"]
    assert cert["subject_cn"] == HOST and cert["issuer_cn"] == "VERA NOC test root"
    assert len(cert["sha256"]) == 64 and cert["tls_version"] in ("TLSv1.2", "TLSv1.3")
    assert cert["days_left"] > 80 and cert["alpn"] == "http/1.1"
    # exactly one TCP connection, to the approved address on 443, SNI = host
    assert [a for s, a in net.connects if s.type == socket.SOCK_STREAM] == [(PUBLIC4, 443)]
    assert server.sni == [HOST]
    req = server.request.decode()
    assert req.startswith("GET /generate_204 HTTP/1.1\r\n") and f"Host: {HOST}\r\n" in req
    assert "Connection: close" in req
    # both sockets bound to Ethernet; both routes checked before and after
    for sock in net.sockets:
        assert sock.opts[(0, 31)] == struct.pack("!I", 11) and sock.bound[0] == ETH.address
    assert (11, "192.168.10.1", ETH.address) in net.route_calls
    assert net.route_calls.count((11, PUBLIC4, ETH.address)) == 2
    assert d["evidence"] == {"route": True, "binding": True, "source": True, "route_after": True}


def test_expected_body_with_content_length(tls):
    body = b"Microsoft Connect Test"
    net, server = tls(response=b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s"
                      % (len(body), body))
    r = https(ETH, PUBLIC4, URL, expected=200, body=body)
    assert r.outcome == "SUCCESS" and r.details["body_match"] is True


def test_expected_body_chunked_and_split_writes(tls):
    net, server = tls(chunks=[b"HTTP/1.1 200 OK\r\nTransfer-", b"Encoding: chunked\r\n\r\n5\r\nhel",
                              b"lo\r\n6;ext=1\r\n world\r\n0\r\n\r\n"])
    r = https(ETH, PUBLIC4, URL, expected=200, body=b"hello world")
    assert r.outcome == "SUCCESS", r.details


def test_interim_100_then_204(tls):
    net, server = tls(response=b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 204 No Content\r\n\r\n")
    assert https(ETH, PUBLIC4, URL).outcome == "SUCCESS"


# ------------------------------------------------------------------ unexpected responses
def test_body_mismatch(tls):
    net, server = tls(response=b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\nlogin.htm")
    r = https(ETH, PUBLIC4, URL, expected=200, body=b"success")
    assert r.outcome == "UNEXPECTED_RESPONSE" and r.details["body_match"] is False
    assert r.details["reason"] == "unexpected_body" and r.verification == "VERIFIED"


def test_redirect_is_not_followed(tls):
    net, server = tls(response=b"HTTP/1.1 302 Found\r\nLocation: http://portal.hotel-wifi.net/"
                               b"login?mac=xx\r\nContent-Length: 0\r\n\r\n")
    r = https(ETH, PUBLIC4, URL)
    assert r.outcome == "UNEXPECTED_RESPONSE" and r.details["reason"] == "redirect_not_followed"
    assert r.details["location_host"] == "portal.hotel-wifi.net"      # host only, no query
    assert "mac" not in str(r.details)
    assert len([s for s in net.sockets if s.type == socket.SOCK_STREAM]) == 1


def test_wrong_status(tls):
    net, server = tls(response=b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n")
    r = https(ETH, PUBLIC4, URL)
    assert r.outcome == "UNEXPECTED_RESPONSE" and r.details["status"] == 503


@pytest.mark.parametrize("response,reason", [
    (b"HTTP/1.1 204 No Content\r\nX: " + b"a" * 20000 + b"\r\n\r\n", "header_too_large"),
    (b"SSH-2.0-OpenSSH\r\n\r\n", "bad_status_line"),
    (b"HTTP/1.1 204 No Content\r\nbroken header\r\n\r\n", "bad_header"),
    (b"HTTP/1.1 204", "incomplete_response"),
    (b"", "empty_response"),
], ids=["huge_header", "not_http", "bad_header", "incomplete", "empty"])
def test_bad_http(tls, response, reason):
    net, server = tls(response=response)
    r = https(ETH, PUBLIC4, URL)
    assert r.outcome == "UNEXPECTED_RESPONSE" and r.details["reason"] == reason


def test_server_silence_after_handshake_times_out(tls):
    net, server = tls(mode="hang")
    r = https(ETH, PUBLIC4, URL, timeout=1.0)
    assert r.outcome == "TIMEOUT" and r.verification == "VERIFIED"
    assert r.details["tls_ms"] is not None and r.details["ttfb_ms"] is None


# ------------------------------------------------------------------ TLS failures
@pytest.mark.parametrize("leaf,fragment", [
    ("other", "Hostname mismatch"),
    ("expired", "expired"),
    ("rogue", "unable to get local issuer"),
])
def test_certificate_failures(tls, leaf, fragment):
    net, server = tls(leaf=leaf)
    r = https(ETH, PUBLIC4, URL)
    assert r.outcome == "TLS_FAILURE" and r.verification == "VERIFIED"
    assert r.details["reason"] == "certificate_rejected"
    assert fragment.lower() in r.details["verify_message"].lower()
    assert server.request == b""              # no HTTP request was ever sent


def test_peer_closes_during_handshake(tls):
    net, server = tls(mode="close_now")
    r = https(ETH, PUBLIC4, URL)
    assert r.outcome == "TLS_FAILURE" and r.details["reason"] in ("tls_eof", "tls_transport_failed")


def test_insecure_context_is_refused_before_any_packet(tls, monkeypatch):
    net, server = tls()

    def insecure():
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    monkeypatch.setattr(net, "ssl_context", insecure)
    r = https(ETH, PUBLIC4, URL)
    assert r.outcome == "PROBE_ERROR" and r.details["reason"] == "insecure_tls_context"
    assert not net.sockets


# ------------------------------------------------------------------ DNS stage and rebinding
@pytest.mark.parametrize("answers,policy", [
    (["192.168.10.1"], "non_public"),        # the router admin page
    (["127.0.0.1"], "loopback"),
    (["10.0.0.5"], "non_public"),
    (["169.254.169.254"], "link_local"),     # cloud metadata
    (["100.64.1.1"], "non_public"),
    (["0.0.0.0"], "unspecified"),
])
def test_rebinding_to_private_answers_never_connects(tls, answers, policy):
    net, server = tls(leaf=None)
    net.dns_answers = answers
    r = https(ETH, PUBLIC4, URL)
    assert r.outcome == "UNEXPECTED_RESPONSE" and r.details["reason"] == "unsafe_dns_answer"
    assert r.details["rejected_answers"] == [policy]
    assert all(s.type == socket.SOCK_DGRAM for s in net.sockets)


def test_mixed_answers_use_only_the_public_one(tls):
    net, server = tls()
    net.dns_answers = ["10.0.0.5", PUBLIC4]
    r = https(ETH, PUBLIC4, URL)
    assert r.outcome == "SUCCESS"
    assert [a for s, a in net.connects if s.type == socket.SOCK_STREAM] == [(PUBLIC4, 443)]
    assert r.details["rejected_answers"] == ["non_public"]


def test_public_answer_on_adapter_lan_is_refused(tls):
    net, server = tls(leaf=None)
    lan = dataclasses.replace(ETH, address="81.0.0.20", gateway="81.0.0.1", dns=("81.0.0.1",))
    net.dns_answers = ["81.0.0.1"]
    r = https(lan, "81.0.0.1", URL)
    assert r.details["reason"] == "unsafe_dns_answer"
    assert r.details["rejected_answers"] == ["adapter_neighbour"]


def test_nxdomain_is_dns_failure(tls):
    net, server = tls(leaf=None)
    net.dns_rcode = 3
    r = https(ETH, PUBLIC4, URL)
    assert r.outcome == "DNS_FAILURE" and r.details["reason"] == "nxdomain"
    assert r.details["stage"] == "dns" and r.verification == "VERIFIED"


def test_dns_timeout_is_dns_failure(tls):
    net, server = tls(leaf=None)
    net.on_send = None
    r = https(ETH, PUBLIC4, URL, timeout=2.0)
    assert r.outcome == "DNS_FAILURE" and r.details["dns_outcome"] == "TIMEOUT"
    assert r.details["stage"] == "dns"


def test_ipv6_only_adapter_queries_aaaa_and_connects_v6(tls):
    net, server = tls()
    v6 = dataclasses.replace(ETH, address="", prefix=0,
                             details={"ipv6": ["2a0a:aaaa:10::20/64"]}, dns=())
    net.dns_answers = [PUBLIC6]
    r = https(v6, "2620:fe::fe", URL)
    assert r.outcome == "SUCCESS", r.details
    assert r.details["qtype"] == "AAAA"
    assert [a for s, a in net.connects if s.type == socket.SOCK_STREAM] == [(PUBLIC6, 443, 0, 0)]
    assert net.sockets[-1].opts[(41, 31)] == struct.pack("=I", 11)


def test_effective_source_mismatch_on_https_socket_stops_before_tls(tls):
    net, server = tls()

    def on_connect(sock, addr):
        if sock.type == socket.SOCK_STREAM:
            net.effective_source = "192.168.10.250"
    net.on_connect = on_connect
    r = https(ETH, PUBLIC4, URL)
    assert r.outcome == "PROBE_ERROR" and r.details["reason"] == "effective_source_mismatch"
    stream = [s for s in net.sockets if s.type == socket.SOCK_STREAM][0]
    assert stream.sent == []                 # no ClientHello left


def test_route_to_destination_misrouted_fails_closed(tls):
    net, server = tls(leaf=None)

    def route(ad, dst, src):
        index = ad.index if dst != PUBLIC4 else 17
        return {"ok": True, "index": index, "source": src, "next_hop": ad.gateway}
    net.route_fn = route
    r = https(ETH, "192.168.10.1", URL)
    assert r.outcome == "PROBE_ERROR" and r.verification == "UNVERIFIED"
    assert r.details["reason"] == "route_index_mismatch"
    assert r.details["dns_answers"] == [PUBLIC4]          # DNS ran, TCP never did
    assert all(s.type == socket.SOCK_DGRAM for s in net.sockets)


# ------------------------------------------------------------------ request validation
@pytest.mark.parametrize("url,reason", [
    ("http://check.vera-noc.net/", "url_not_https"),
    ("ftp://check.vera-noc.net/", "url_not_https"),
    ("https://check.vera-noc.net:8443/", "url_port_not_443"),
    ("https://check.vera-noc.net:0/", "url_port_not_443"),
    ("https://user:secret@check.vera-noc.net/", "url_has_credentials"),
    ("https://user@check.vera-noc.net/", "url_has_credentials"),
    ("https://1.1.1.1/", "unsafe_url_host"),
    ("https://[2606:4700:4700::1111]/", "unsafe_url_host"),
    ("https://localhost/", "unsafe_url_host"),
    ("https://router.local/", "unsafe_url_host"),
    ("https://nas.home.arpa/", "unsafe_url_host"),
    ("https://intranet/", "unsafe_url_host"),
    ("https://check.vera-noc.net/a b", "invalid_url"),
    ("https://check.vera-noc.net/\r\nX: y", "invalid_url"),
    ("https://check.vera-noc.net:99999/", "invalid_url"),
    ("https://", "unsafe_url_host"),
    ("", "invalid_url"),
    (None, "invalid_url"),
])
def test_url_rejections_send_nothing(tls, url, reason):
    net, server = tls(leaf=None)
    r = https(ETH, PUBLIC4, url)
    assert r.outcome == "PROBE_ERROR" and r.details["reason"] == reason
    assert not net.sockets


@pytest.mark.parametrize("expected,body,reason", [
    (99, None, "invalid_expected_status"), ("204", None, "invalid_expected_status"),
    (True, None, "invalid_expected_status"), (200, "text", "invalid_expected_body"),
    (200, b"x" * 70000, "invalid_expected_body"),
], ids=["99", "str", "bool", "text_body", "huge_body"])
def test_expectation_validation(tls, expected, body, reason):
    net, server = tls(leaf=None)
    r = https(ETH, PUBLIC4, URL, expected=expected, body=body)
    assert r.details["reason"] == reason and not net.sockets


def test_https_never_raises_on_internal_bug(tls, monkeypatch):
    net, server = tls(leaf=None)
    monkeypatch.setattr(net, "ssl_context", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    r = https(ETH, PUBLIC4, URL)
    assert r.outcome == "PROBE_ERROR"
