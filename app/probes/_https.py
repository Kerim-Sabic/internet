"""HTTPS probe: direct DNS over the adapter, then TCP 443, TLS and one small GET.

The host name is resolved with the adapter-bound DNS probe against the given
resolver (never the system resolver, so there is no silent fallback to another
adapter). Only an answer that is a public Internet address (not private,
loopback, link-local, on the adapter's subnet, its gateway ...) is used, and
the connection goes to exactly that address on port 443: one resolution, no
second lookup, so DNS rebinding cannot redirect the probe. TLS uses the
standard trust store with SNI and hostname verification. Redirects are not
followed; only the status line, headers and (if asked) a small body are read.
"""
from __future__ import annotations

import hashlib
import re
import socket
import ssl
import time
from urllib.parse import urlsplit

from app.model import Result

from . import _core, _dns, _policy, _tcp
from ._core import ProbeFailure

HTTPS_PORT = 443
MAX_URL = 2048
MAX_HEAD = 16 * 1024
MAX_BODY = 64 * 1024
MAX_CHUNK_LINE = 1024
USER_AGENT = "VERA-NOC-probe/1"
_STATUS = re.compile(rb"HTTP/1\.[01] ([1-5][0-9][0-9])(?: [\x09\x20-\x7e\x80-\xff]*)?")
_HEADER_NAME = re.compile(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_URL_BAD = re.compile(r"[\x00-\x20\x7f\\]")
# Transport failures while resolving the host count as a DNS failure of the HTTPS check.
_DNS_STAGE_FAILURES = {"TIMEOUT", "UNEXPECTED_RESPONSE", "CONNECTION_REFUSED", "HOST_UNREACHABLE"}


# ----------------------------------------------------------------- request checks
def check_url(url):
    """Return (host, request target) for an approved https URL, else ProbeFailure."""
    if not isinstance(url, str) or not url or len(url) > MAX_URL or _URL_BAD.search(url):
        raise ProbeFailure("PROBE_ERROR", "invalid_url")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ProbeFailure("PROBE_ERROR", "invalid_url")
    if parts.scheme.lower() != "https":
        raise ProbeFailure("PROBE_ERROR", "url_not_https")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ProbeFailure("PROBE_ERROR", "url_has_credentials")
    if port not in (None, HTTPS_PORT):
        raise ProbeFailure("PROBE_ERROR", "url_port_not_443")
    host = (parts.hostname or "").rstrip(".").lower()
    reason = _policy.hostname_reason(host)
    if reason:
        raise ProbeFailure("PROBE_ERROR", "unsafe_url_host", policy=reason)
    try:
        host.encode("ascii")
    except UnicodeError:
        raise ProbeFailure("PROBE_ERROR", "unsafe_url_host", policy="non_ascii_host")
    target = parts.path or "/"
    if not target.startswith("/"):
        raise ProbeFailure("PROBE_ERROR", "invalid_url")
    if parts.query:
        target += "?" + parts.query
    return host, target


def check_expectation(expected, body):
    if not isinstance(expected, int) or isinstance(expected, bool) or not 100 <= expected <= 599:
        raise ProbeFailure("PROBE_ERROR", "invalid_expected_status")
    if body is not None:
        if not isinstance(body, (bytes, bytearray)) or len(body) > MAX_BODY:
            raise ProbeFailure("PROBE_ERROR", "invalid_expected_body")
        body = bytes(body)
    return expected, body


def secure_context(ctx) -> ssl.SSLContext:
    if not isinstance(ctx, ssl.SSLContext) or ctx.verify_mode != ssl.CERT_REQUIRED \
            or not ctx.check_hostname:
        raise ProbeFailure("PROBE_ERROR", "insecure_tls_context")
    if ctx.minimum_version < ssl.TLSVersion.TLSv1_2:
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        ctx.set_alpn_protocols(["http/1.1"])
    except (NotImplementedError, ssl.SSLError):
        pass
    return ctx


# ----------------------------------------------------------------- TLS over any socket
class Channel:
    """TLS through MemoryBIOs so every read/write honours the shared deadline."""

    def __init__(self, run: _core.Run, sock, ctx: ssl.SSLContext, host: str):
        self.run = run
        self.sock = sock
        self.incoming = ssl.MemoryBIO()
        self.outgoing = ssl.MemoryBIO()
        self.tls = ctx.wrap_bio(self.incoming, self.outgoing, server_side=False,
                                server_hostname=host)
        self.first_byte_at: float | None = None
        self.clean_eof = True

    def _flush(self, stage: str) -> None:
        data = self.outgoing.read()
        if data:
            self.sock.settimeout(self.run.deadline.left(stage))
            try:
                self.sock.sendall(data)
            except OSError as exc:
                raise _transport(exc, stage)

    def _fill(self, stage: str) -> None:
        self.sock.settimeout(self.run.deadline.left(stage))
        try:
            data = self.sock.recv(16384)
        except OSError as exc:
            raise _transport(exc, stage)
        if data:
            self.incoming.write(data)
        else:
            self.incoming.write_eof()

    def handshake(self) -> None:
        while True:
            try:
                self.tls.do_handshake()
                self._flush("tls")
                return
            except ssl.SSLWantReadError:
                self._flush("tls")
                if self.incoming.eof:
                    raise ProbeFailure("TLS_FAILURE", "tls_eof", sent=True, stage="tls")
                self._fill("tls")
            except ssl.SSLCertVerificationError as exc:
                raise ProbeFailure("TLS_FAILURE", "certificate_rejected", sent=True, stage="tls",
                                   verify_code=getattr(exc, "verify_code", None),
                                   verify_message=str(getattr(exc, "verify_message", ""))[:120])
            except ssl.SSLEOFError:
                raise ProbeFailure("TLS_FAILURE", "tls_eof", sent=True, stage="tls")
            except ssl.SSLError as exc:
                raise ProbeFailure("TLS_FAILURE", "tls_handshake_failed", sent=True, stage="tls",
                                   tls_error=str(getattr(exc, "reason", None) or "ssl_error")[:80])

    def send(self, data: bytes) -> None:
        try:
            self.tls.write(data)
        except ssl.SSLError as exc:
            raise ProbeFailure("TLS_FAILURE", "tls_write_failed", sent=True, stage="http",
                               tls_error=str(getattr(exc, "reason", None) or "ssl_error")[:80])
        self._flush("http")

    def recv(self, size: int) -> bytes:
        while True:
            try:
                data = self.tls.read(size)
            except ssl.SSLWantReadError:
                self._flush("http")
                if self.incoming.eof:
                    self.clean_eof = False
                    return b""
                self._fill("http")
                continue
            except ssl.SSLZeroReturnError:
                return b""
            except ssl.SSLEOFError:
                self.clean_eof = False
                return b""
            except ssl.SSLError as exc:
                raise ProbeFailure("TLS_FAILURE", "tls_read_failed", sent=True, stage="http",
                                   tls_error=str(getattr(exc, "reason", None) or "ssl_error")[:80])
            if data and self.first_byte_at is None:
                self.first_byte_at = _core.backend.clock()
            return data


def _transport(exc: OSError, stage: str) -> ProbeFailure:
    kind = "tls" if stage == "tls" else "exchange"
    return ProbeFailure(_core.classify_oserror(exc, kind), stage + "_transport_failed",
                        sent=True, error=_core.error_name(exc), stage=stage)


def certificate_details(tls) -> dict:
    info: dict = {}
    try:
        cert = tls.getpeercert() or {}
        der = tls.getpeercert(binary_form=True) or b""
    except (ValueError, ssl.SSLError):
        return info

    def pick(rdns, key):
        for rdn in rdns or ():
            for name, value in rdn:
                if name == key:
                    return str(value)[:128]
        return None

    info["subject_cn"] = pick(cert.get("subject"), "commonName")
    info["issuer_cn"] = pick(cert.get("issuer"), "commonName")
    info["issuer_o"] = pick(cert.get("issuer"), "organizationName")
    info["san_count"] = len(cert.get("subjectAltName") or ())
    for key, out in (("notBefore", "not_before_ms"), ("notAfter", "not_after_ms")):
        if cert.get(key):
            try:
                info[out] = int(ssl.cert_time_to_seconds(cert[key]) * 1000)
            except (ValueError, OverflowError):
                pass
    if "not_after_ms" in info:
        info["days_left"] = round((info["not_after_ms"] / 1000.0 - time.time()) / 86400.0, 1)
    if der:
        info["sha256"] = hashlib.sha256(der).hexdigest()
    info["tls_version"] = tls.version()
    cipher = tls.cipher()
    info["cipher"] = cipher[0] if cipher else None
    info["alpn"] = tls.selected_alpn_protocol()
    return info


# ----------------------------------------------------------------- HTTP
def _read_head(chan: Channel) -> tuple[int, dict, bytes, str]:
    """Read one response head (skipping 1xx). Returns (status, headers, rest, version)."""
    buf = b""
    for _ in range(5):
        while b"\r\n\r\n" not in buf:
            if len(buf) > MAX_HEAD:
                raise ProbeFailure("UNEXPECTED_RESPONSE", "header_too_large", sent=True,
                                   stage="http")
            chunk = chan.recv(4096)
            if not chunk:
                raise ProbeFailure("UNEXPECTED_RESPONSE",
                                   "empty_response" if not buf else "incomplete_response",
                                   sent=True, stage="http")
            buf += chunk
        head, buf = buf.split(b"\r\n\r\n", 1)
        if len(head) > MAX_HEAD:
            raise ProbeFailure("UNEXPECTED_RESPONSE", "header_too_large", sent=True, stage="http")
        lines = head.split(b"\r\n")
        match = _STATUS.fullmatch(lines[0])
        if not match:
            raise ProbeFailure("UNEXPECTED_RESPONSE", "bad_status_line", sent=True, stage="http")
        status = int(match.group(1))
        headers: dict[str, str] = {}
        for line in lines[1:]:
            name, sep, value = line.partition(b":")
            if not sep or not _HEADER_NAME.fullmatch(name):
                raise ProbeFailure("UNEXPECTED_RESPONSE", "bad_header", sent=True, stage="http")
            key = name.decode("ascii").lower()
            text = value.strip(b" \t").decode("latin-1")
            headers[key] = headers[key] + "," + text if key in headers else text
        if 100 <= status < 200 and status != 101:
            continue
        return status, headers, buf, lines[0][5:8].decode("ascii")
    raise ProbeFailure("UNEXPECTED_RESPONSE", "too_many_interim_responses", sent=True,
                       stage="http")


def _read_body(chan: Channel, status: int, headers: dict, rest: bytes, limit: int):
    """Read at most limit decoded body bytes. Returns (body, complete)."""
    if status in (204, 304) or 100 <= status < 200:
        return b"", True
    encoding = headers.get("transfer-encoding", "").lower()
    if encoding:
        if encoding != "chunked":
            return b"", False
        return _read_chunked(chan, rest, limit)
    length = headers.get("content-length")
    if length is not None:
        if not length.isdigit() or len(length) > 12:
            raise ProbeFailure("UNEXPECTED_RESPONSE", "bad_content_length", sent=True,
                               stage="http")
        size = int(length)
        if size > limit:
            return b"", False
        body = rest[:size]
        while len(body) < size:
            chunk = chan.recv(min(16384, size - len(body)))
            if not chunk:
                return body, False
            body += chunk
        return body[:size], True
    body = rest
    while len(body) <= limit:
        chunk = chan.recv(16384)
        if not chunk:
            return body, True       # close-delimited; unclean TLS EOF is noted separately
        body += chunk
    return body[:limit], False


def _read_chunked(chan: Channel, buf: bytes, limit: int):
    body = b""

    def need_line(data: bytes) -> tuple[bytes, bytes]:
        while b"\r\n" not in data:
            if len(data) > MAX_CHUNK_LINE:
                raise ProbeFailure("UNEXPECTED_RESPONSE", "bad_chunk", sent=True, stage="http")
            more = chan.recv(4096)
            if not more:
                raise ProbeFailure("UNEXPECTED_RESPONSE", "incomplete_response", sent=True,
                                   stage="http")
            data += more
        line, _, data = data.partition(b"\r\n")
        return line, data

    while True:
        line, buf = need_line(buf)
        size_text = line.split(b";", 1)[0].strip()
        if not size_text or len(size_text) > 8 or \
                not all(c in b"0123456789abcdefABCDEF" for c in size_text):
            raise ProbeFailure("UNEXPECTED_RESPONSE", "bad_chunk", sent=True, stage="http")
        size = int(size_text, 16)
        if size == 0:
            return body, True
        if len(body) + size > limit:
            return body, False
        while len(buf) < size + 2:
            more = chan.recv(16384)
            if not more:
                raise ProbeFailure("UNEXPECTED_RESPONSE", "incomplete_response", sent=True,
                                   stage="http")
            buf += more
        if buf[size:size + 2] != b"\r\n":
            raise ProbeFailure("UNEXPECTED_RESPONSE", "bad_chunk", sent=True, stage="http")
        body += buf[:size]
        buf = buf[size + 2:]


def _location_host(value: str | None) -> str | None:
    if not value:
        return None
    try:
        host = urlsplit(value.strip()).hostname
    except ValueError:
        return None
    return host[:253].lower() if host else None


# ----------------------------------------------------------------- probe
def _family_for(adapter) -> str:
    addr = _policy.parse_ip(getattr(adapter, "address", ""))
    return "A" if addr is not None and addr.version == 4 else "AAAA"


def https(adapter, server: str, url: str, expected: int = 204, body: bytes | None = None,
          timeout: float = 5.0) -> Result:
    """Resolve url's host via `server` over adapter, then GET url over TLS on port 443."""

    def run_probe(run: _core.Run) -> Result:
        host, target = check_url(url)
        status_wanted, body_wanted = check_expectation(expected, body)
        resolver, scope = _dns.resolver_target(adapter, server)
        wire, labels, qtype = _dns.check_query(host, _family_for(adapter))
        d = run.details
        d.update(server=str(resolver), host=host, qtype=qtype, expected=status_wanted,
                 dns_ms=None, tcp_ms=None, tls_ms=None, ttfb_ms=None, status=None,
                 certificate=None)
        ctx = secure_context(_core.backend.ssl_context())   # before any packet is sent
        clock = _core.backend.clock
        started = clock()

        # 1. direct DNS over this adapter
        try:
            outcome, dns_ms, reply = _dns.resolve(run, resolver, scope, wire, labels, qtype,
                                                  prefix="dns_")
        except ProbeFailure as failure:
            failure.extra["stage"] = "dns"
            if failure.outcome in _DNS_STAGE_FAILURES:
                failure.extra["dns_outcome"] = failure.outcome
                failure.outcome = "DNS_FAILURE"
            raise
        d["dns_ms"] = dns_ms
        if outcome != "SUCCESS":
            d["stage"] = "dns"
            return run.finish("DNS_FAILURE", None, d.get("dns_dns_reason") or "dns_failure")

        # 2. pick an approved public destination (DNS rebinding guard)
        destination = None
        rejected = []
        for answer in reply.answers:
            ip = _policy.parse_ip(answer)
            why = _policy.internet_reason(ip, adapter) if ip is not None else "unparsable"
            if why is None:
                destination = ip
                break
            rejected.append(why)
        if rejected:
            d["rejected_answers"] = rejected[:8]
        if destination is None:
            d["stage"] = "dns"
            return run.finish("UNEXPECTED_RESPONSE", None, "unsafe_dns_answer")
        d["destination"] = str(destination)
        d["port"] = HTTPS_PORT

        # 3. TCP to exactly that address, port 443, from this adapter
        source, dscope = run.plan(destination)
        sock = run.open(destination, source, dscope, socket.SOCK_STREAM)
        try:
            d["tcp_ms"] = _tcp.connect(run, sock, destination, HTTPS_PORT, source, dscope, "tcp")

            # 4. TLS with SNI + hostname verification
            chan = Channel(run, sock, ctx, host)
            tls_start = clock()
            chan.handshake()
            d["tls_ms"] = round((clock() - tls_start) * 1000.0, 3)
            d["certificate"] = certificate_details(chan.tls)

            # 5. one GET, no redirects, bounded read
            request = (f"GET {target} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: {USER_AGENT}\r\n"
                       "Accept: */*\r\nAccept-Encoding: identity\r\nCache-Control: no-cache\r\n"
                       "Connection: close\r\n\r\n").encode("ascii")
            sent_at = clock()
            chan.send(request)
            status, headers, rest, version = _read_head(chan)
            first = chan.first_byte_at if chan.first_byte_at is not None else clock()
            d["ttfb_ms"] = round((first - sent_at) * 1000.0, 3)
            d["status"] = status
            d["http_version"] = version
            latency = round((clock() - started) * 1000.0, 3)
            if 300 <= status < 400:
                d["redirect"] = True
                d["location_host"] = _location_host(headers.get("location"))
            if status != status_wanted:
                d["stage"] = "http"
                return run.finish("UNEXPECTED_RESPONSE", latency,
                                  "redirect_not_followed" if d.get("redirect") else
                                  "unexpected_status")
            if body_wanted is not None:
                data, complete = _read_body(chan, status, headers, rest,
                                            min(MAX_BODY, len(body_wanted) + 1))
                d["body_bytes"] = len(data)
                d["body_complete"] = complete
                if not chan.clean_eof:
                    d["tls_unclean_eof"] = True
                d["body_match"] = bool(complete and data == body_wanted)
                if not d["body_match"]:
                    d["body_sha256"] = hashlib.sha256(data).hexdigest()
                    d["stage"] = "http"
                    return run.finish("UNEXPECTED_RESPONSE", latency, "unexpected_body")
            return run.finish("SUCCESS", latency)
        finally:
            _core.close_quietly(sock)

    return _core.guarded("https", adapter, timeout, 5.0, run_probe)
