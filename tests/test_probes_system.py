"""system_dns: Windows DNS Client probe. Offline: fakes, plus one cache-only real call."""
from __future__ import annotations

import ctypes
import ipaddress
import sys
import threading

import pytest

from app.probes import _sysdns, system_dns

IP1 = ipaddress.IPv4Address("1.1.1.1").packed
IP2 = ipaddress.IPv4Address("1.0.0.1").packed


class FakeResolver:
    def __init__(self, status=0, records=(), exc=None):
        self.status, self.records, self.exc = status, list(records), exc
        self.calls = []

    def supported(self):
        return True

    def query(self, name, qtype, timeout, options=0):
        self.calls.append((name, qtype, timeout))
        if self.exc:
            raise self.exc
        return self.status, self.records


@pytest.fixture
def resolver(monkeypatch):
    def use(**kwargs):
        fake = FakeResolver(**kwargs)
        monkeypatch.setattr(_sysdns, "backend", fake)
        return fake
    return use


def test_success_partially_verified_with_ttl_and_cname(resolver):
    fake = resolver(records=[(5, 60, 1, b"", "edge.cdn-host.net"), (1, 300, 1, IP1, None),
                             (1, 30, 1, IP2, None), (1, 5, 2, IP2, None),       # authority
                             (28, 9, 1, b"\0" * 16, None)])                     # other type
    r = system_dns("Probe.Vera-Noc.net.", 2.0)
    assert r.outcome == "SUCCESS" and r.verification == "PARTIALLY_VERIFIED"
    d = r.details
    assert d["path"] == "System" and d["answers"] == ["1.1.1.1", "1.0.0.1"]
    assert d["ttl"] == 30 and d["cnames"] == 1 and d["rcode"] == "NOERROR"
    assert d["domain"] == "probe.vera-noc.net" and d["qtype"] == "A"
    assert fake.calls == [("probe.vera-noc.net", 1, 2.0)]
    assert r.latency_ms is not None


def test_aaaa_keyword(resolver):
    resolver(records=[(28, 50, 1, ipaddress.IPv6Address("2606:4700:4700::1111").packed, None)])
    r = system_dns("probe.vera-noc.net", qtype="AAAA")
    assert r.details["answers"] == ["2606:4700:4700::1111"]


@pytest.mark.parametrize("status,outcome,reason,rcode", [
    (9003, "DNS_FAILURE", "nxdomain", "NXDOMAIN"),
    (11001, "DNS_FAILURE", "nxdomain", "NXDOMAIN"),
    (9501, "DNS_FAILURE", "nodata", "NOERROR"),
    (9002, "DNS_FAILURE", "servfail", "SERVFAIL"),
    (9005, "DNS_FAILURE", "refused", "REFUSED"),
    (9852, "DNS_FAILURE", "no_dns_servers", None),
    (1460, "TIMEOUT", "timeout", None),
    (9999, "DNS_FAILURE", "status_9999", None),
    (5, "PROBE_ERROR", "status_5", None),
    (123, "PROBE_ERROR", "invalid_name", None),
])
def test_status_mapping(resolver, status, outcome, reason, rcode):
    resolver(status=status)
    r = system_dns("probe.vera-noc.net")
    assert (r.outcome, r.details["reason"], r.details["rcode"]) == (outcome, reason, rcode)
    assert r.verification == ("UNVERIFIED" if outcome == "PROBE_ERROR" else "PARTIALLY_VERIFIED")


def test_success_without_addresses_is_nodata(resolver):
    resolver(records=[(5, 60, 1, b"", "x.net")])
    r = system_dns("probe.vera-noc.net")
    assert r.outcome == "DNS_FAILURE" and r.details["reason"] == "nodata"


@pytest.mark.parametrize("exc,outcome,reason", [
    (_sysdns.Busy(), "PROBE_ERROR", "resolver_busy"),
    (_sysdns.Timeout(), "TIMEOUT", "timeout"),
    (OSError("dnsapi_unavailable"), "PROBE_ERROR", "resolver_unavailable"),
    (RuntimeError("bug"), "PROBE_ERROR", "resolver_unavailable"),
])
def test_backend_exceptions(resolver, exc, outcome, reason):
    resolver(exc=exc)
    r = system_dns("probe.vera-noc.net")
    assert r.outcome == outcome and r.details["reason"] == reason


@pytest.mark.parametrize("domain,timeout,qtype,reason", [
    ("bad..name", 2.0, "A", "invalid_domain"), ("", 2.0, "A", "invalid_domain"),
    (None, 2.0, "A", "invalid_domain"), ("ok.net", 0, "A", "invalid_timeout"),
    ("ok.net", "x", "A", "invalid_timeout"), ("ok.net", 2.0, "TXT", "unsupported_qtype"),
])
def test_input_validation(resolver, domain, timeout, qtype, reason):
    fake = resolver()
    r = system_dns(domain, timeout, qtype=qtype)
    assert r.outcome == "PROBE_ERROR" and r.details["reason"] == reason and not fake.calls


def test_unsupported_platform(monkeypatch):
    class Off(FakeResolver):
        def supported(self):
            return False
    monkeypatch.setattr(_sysdns, "backend", Off())
    assert system_dns("probe.vera-noc.net").details["reason"] == "unsupported_platform"


# ------------------------------------------------------------------ async DnsQueryEx logic
windows = pytest.mark.skipif(sys.platform != "win32", reason="dnsapi structures")


class FakeNative:
    """Real ctypes structures and callback thunk, fake DnsQueryEx/DnsCancelQuery."""

    def __init__(self, real):
        for name in ("DNS_RECORD", "DNS_QUERY_RESULT", "DNS_QUERY_REQUEST", "DNS_QUERY_CANCEL"):
            setattr(self, name, getattr(real, name))
        self.callback = real.callback
        self.callback_ptr = real.callback_ptr
        self.mode = "sync"
        self.status = 0
        self.records_out = [(1, 42, 1, IP1, None)]
        self.released = []
        self.cancels = 0
        self.on_cancel = None
        self.key = None

    def query_ex(self, req_ref, res_ref, cancel_ref):
        req, res = req_ref._obj, res_ref._obj
        assert req.Version == 1 and res.Version == 1
        assert req.QueryName == "probe.vera-noc.net" and req.QueryType == 1
        assert req.pQueryCompletionCallback == self.callback_ptr.value
        self.key = req.pQueryContext
        if self.mode == "sync":
            res.QueryStatus = self.status
            return self.status
        res.QueryStatus = _sysdns.DNS_REQUEST_PENDING
        if self.mode == "immediate":
            res.QueryStatus = self.status
            self.callback(self.key, ctypes.pointer(res))     # through the real C thunk
        return _sysdns.DNS_REQUEST_PENDING

    def cancel(self, ref):
        self.cancels += 1
        if self.on_cancel:
            self.on_cancel()
        return 0

    def records(self, head):
        return list(self.records_out)

    def release(self, head):
        self.released.append(head)


@pytest.fixture
def native(monkeypatch):
    if sys.platform != "win32":
        pytest.skip("Windows only")
    real = _sysdns._get_native()
    fake = FakeNative(real)
    monkeypatch.setattr(_sysdns, "_get_native", lambda: fake)
    monkeypatch.setattr(_sysdns, "_native", fake)
    monkeypatch.setattr(_sysdns, "CANCEL_GRACE_S", 0.05)
    with _sysdns._lock:
        assert not _sysdns._pending
    yield fake
    with _sysdns._lock:
        _sysdns._pending.clear()


@windows
def test_sync_completion_frees_records(native):
    status, recs = _sysdns.WindowsResolver().query("probe.vera-noc.net", 1, 1.0)
    assert status == 0 and recs == native.records_out
    assert len(native.released) == 1 and _sysdns.pending_count() == 0


@windows
def test_async_completion_through_native_thunk(native):
    native.mode = "immediate"
    status, recs = _sysdns.WindowsResolver().query("probe.vera-noc.net", 1, 1.0)
    assert status == 0 and len(native.released) == 1 and _sysdns.pending_count() == 0


@windows
def test_timeout_cancels_and_frees_when_callback_follows(native):
    native.mode = "pending"
    native.on_cancel = lambda: _sysdns._on_complete(native.key, None)
    threads = threading.active_count()
    with pytest.raises(_sysdns.Timeout):
        _sysdns.WindowsResolver().query("probe.vera-noc.net", 1, 0.05)
    assert native.cancels == 1 and len(native.released) == 1
    assert _sysdns.pending_count() == 0
    assert threading.active_count() == threads          # no thread was created


@windows
def test_late_callback_after_abandon_frees_once(native):
    native.mode = "pending"
    with pytest.raises(_sysdns.Timeout):
        _sysdns.WindowsResolver().query("probe.vera-noc.net", 1, 0.05)
    assert _sysdns.pending_count() == 1 and native.released == []
    _sysdns._on_complete(native.key, None)               # Windows finally completes it
    assert _sysdns.pending_count() == 0 and len(native.released) == 1
    _sysdns._on_complete(native.key, None)               # duplicate: ignored
    assert len(native.released) == 1


@windows
def test_pending_cap_reports_busy_instead_of_queueing(native, monkeypatch):
    native.mode = "pending"
    keys = []
    for _ in range(_sysdns.MAX_PENDING):
        with pytest.raises(_sysdns.Timeout):
            _sysdns.WindowsResolver().query("probe.vera-noc.net", 1, 0.01)
        keys.append(native.key)
    monkeypatch.setattr(_sysdns, "backend", _sysdns.WindowsResolver())
    r = system_dns("probe.vera-noc.net", 0.01)
    assert r.outcome == "PROBE_ERROR" and r.details["reason"] == "resolver_busy"
    for key in keys:
        _sysdns._on_complete(key, None)
    assert _sysdns.pending_count() == 0


@windows
def test_callback_never_raises_into_native_code(native):
    native.callback(123456789, None)          # unknown context through the C thunk
    _sysdns._on_complete("garbage", object())


@windows
def test_end_to_end_through_system_dns_with_fake_native(native, monkeypatch):
    native.mode = "immediate"
    monkeypatch.setattr(_sysdns, "backend", _sysdns.WindowsResolver())
    r = system_dns("probe.vera-noc.net")
    assert r.outcome == "SUCCESS" and r.details["answers"] == ["1.1.1.1"]
    assert r.details["ttl"] == 42


# ------------------------------------------------------------------ real dnsapi, cache only
@windows
def test_real_dnsapi_cache_only_localhost():
    """Real DnsQueryEx with DNS_QUERY_NO_WIRE_QUERY: answered locally, nothing on the wire."""
    real = _sysdns.WindowsResolver()
    assert ctypes.sizeof(_sysdns._get_native().DNS_QUERY_CANCEL) == 32
    status, records = real.query("localhost", 1, 1.0, _sysdns.DNS_QUERY_NO_WIRE_QUERY)
    assert status in (0, 9501, 9003)
    if status == 0:
        assert any(r[0] == 1 and r[3] == b"\x7f\x00\x00\x01" for r in records)
    assert _sysdns.pending_count() == 0
