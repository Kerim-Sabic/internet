"""What applications see: the Windows DNS Client (cached resolver), path 'System'.

Uses DnsQueryEx asynchronously (Windows 8+): the query runs inside the DNS
Client, completion arrives on a Windows thread-pool callback, and on timeout
the query is cancelled with DnsCancelQuery. No Python thread is created, so a
hung lookup cannot leak threads. Native structures stay referenced until the
completion callback has run (Microsoft: "should not free this structure until
the DNS_QUERY_COMPLETION_ROUTINE callback is invoked"); if the callback never
arrives the few hundred bytes stay referenced rather than risk a crash. At most
MAX_PENDING lookups may be outstanding; beyond that the probe reports
PROBE_ERROR 'resolver_busy' instead of queueing.

This result is not bound to an adapter, so it is never VERIFIED: completed
lookups are PARTIALLY_VERIFIED, failures of the probe itself UNVERIFIED.
"""
from __future__ import annotations

import atexit
import ctypes
import ipaddress
import itertools
import sys
import threading
import time
from typing import Any

from app.model import Result

from . import _dnswire

DNS_QUERY_REQUEST_VERSION1 = 1
DNS_QUERY_RESULTS_VERSION1 = 1
DNS_REQUEST_PENDING = 9506
DNS_QUERY_STANDARD = 0x0
DNS_QUERY_NO_WIRE_QUERY = 0x10      # cache/hosts only: used by the offline self-test
DNS_FREE_RECORD_LIST = 1
# DNSREC_ANSWER is 1; locally synthesised answers (localhost, hosts file) come back
# with section 0. Authority (2) and additional (3) records are never answers.
ANSWER_SECTIONS = (0, 1)
MAX_PENDING = 4
CANCEL_GRACE_S = 0.5

_STATUS = {
    0: ("SUCCESS", "NOERROR", None),
    9501: ("DNS_FAILURE", "NOERROR", "nodata"),         # DNS_INFO_NO_RECORDS
    11004: ("DNS_FAILURE", "NOERROR", "nodata"),        # WSANO_DATA
    9003: ("DNS_FAILURE", "NXDOMAIN", "nxdomain"),      # DNS_ERROR_RCODE_NAME_ERROR
    11001: ("DNS_FAILURE", "NXDOMAIN", "nxdomain"),     # WSAHOST_NOT_FOUND
    9002: ("DNS_FAILURE", "SERVFAIL", "servfail"),
    11002: ("DNS_FAILURE", "SERVFAIL", "servfail"),     # WSATRY_AGAIN
    9005: ("DNS_FAILURE", "REFUSED", "refused"),
    9001: ("DNS_FAILURE", "FORMERR", "formerr"),
    9004: ("DNS_FAILURE", "NOTIMP", "notimp"),
    9852: ("DNS_FAILURE", None, "no_dns_servers"),      # DNS_ERROR_NO_DNS_SERVERS
    1460: ("TIMEOUT", None, "timeout"),                 # ERROR_TIMEOUT
    9705: ("TIMEOUT", None, "timeout"),                 # DNS_ERROR_RECORD_TIMED_OUT
    1223: ("TIMEOUT", None, "cancelled"),               # ERROR_CANCELLED (our cancel)
    123: ("PROBE_ERROR", None, "invalid_name"),         # ERROR_INVALID_NAME
    9560: ("PROBE_ERROR", None, "invalid_name"),        # DNS_ERROR_INVALID_NAME_CHAR
    87: ("PROBE_ERROR", None, "invalid_parameter"),
}


class Busy(Exception):
    pass


class Timeout(Exception):
    pass


# ----------------------------------------------------------------- native binding
class _Native:
    """ctypes binding to dnsapi.dll. Created lazily, only on Windows."""

    def __init__(self):
        from ctypes import wintypes

        class DNS_RECORD(ctypes.Structure):
            pass

        class _DATA(ctypes.Union):
            _fields_ = [("pointer", ctypes.c_void_p), ("raw", ctypes.c_ubyte * 16)]

        DNS_RECORD._fields_ = [
            ("pNext", ctypes.POINTER(DNS_RECORD)), ("pName", ctypes.c_wchar_p),
            ("wType", wintypes.WORD), ("wDataLength", wintypes.WORD),
            ("Flags", wintypes.DWORD), ("dwTtl", wintypes.DWORD),
            ("dwReserved", wintypes.DWORD), ("Data", _DATA)]

        class DNS_QUERY_RESULT(ctypes.Structure):
            _fields_ = [("Version", wintypes.ULONG), ("QueryStatus", wintypes.LONG),
                        ("QueryOptions", ctypes.c_uint64),
                        ("pQueryRecords", ctypes.POINTER(DNS_RECORD)),
                        ("Reserved", ctypes.c_void_p)]

        class DNS_QUERY_REQUEST(ctypes.Structure):
            _fields_ = [("Version", wintypes.ULONG), ("QueryName", ctypes.c_wchar_p),
                        ("QueryType", wintypes.WORD), ("QueryOptions", ctypes.c_uint64),
                        ("pDnsServerList", ctypes.c_void_p), ("InterfaceIndex", wintypes.ULONG),
                        ("pQueryCompletionCallback", ctypes.c_void_p),
                        ("pQueryContext", ctypes.c_void_p)]

        class DNS_QUERY_CANCEL(ctypes.Structure):
            _fields_ = [("Reserved", ctypes.c_char * 32)]

        self.DNS_RECORD = DNS_RECORD
        self.DNS_QUERY_RESULT = DNS_QUERY_RESULT
        self.DNS_QUERY_REQUEST = DNS_QUERY_REQUEST
        self.DNS_QUERY_CANCEL = DNS_QUERY_CANCEL
        dll = ctypes.WinDLL("dnsapi")
        self.query_ex = dll.DnsQueryEx
        self.query_ex.argtypes = [ctypes.POINTER(DNS_QUERY_REQUEST),
                                  ctypes.POINTER(DNS_QUERY_RESULT),
                                  ctypes.POINTER(DNS_QUERY_CANCEL)]
        self.query_ex.restype = wintypes.LONG
        self.cancel = dll.DnsCancelQuery
        self.cancel.argtypes = [ctypes.POINTER(DNS_QUERY_CANCEL)]
        self.cancel.restype = wintypes.LONG
        self.free = dll.DnsFree
        self.free.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.free.restype = None
        callback_type = ctypes.WINFUNCTYPE(None, ctypes.c_void_p,
                                           ctypes.POINTER(DNS_QUERY_RESULT))
        # Module lifetime: Windows may call it until every pending query completes.
        self.callback = callback_type(_on_complete)
        self.callback_ptr = ctypes.cast(self.callback, ctypes.c_void_p)

    def records(self, head) -> list[tuple[int, int, int, bytes, str | None]]:
        """(type, ttl, section, rdata bytes, name) for each record in the list."""
        out = []
        node = head
        count = 0
        while node and count < _dnswire.MAX_RECORDS:
            rec = node.contents
            section = rec.Flags & 0x3
            data = b""
            name = None
            if rec.wType == 1 and rec.wDataLength >= 4:
                data = bytes(rec.Data.raw[:4])
            elif rec.wType == 28 and rec.wDataLength >= 16:
                data = bytes(rec.Data.raw[:16])
            elif rec.wType == 5 and rec.Data.pointer:
                name = ctypes.wstring_at(rec.Data.pointer)[:255]
            out.append((int(rec.wType), int(rec.dwTtl), int(section), data, name))
            node = rec.pNext
            count += 1
        return out

    def release(self, head) -> None:
        if head:
            self.free(ctypes.cast(head, ctypes.c_void_p), DNS_FREE_RECORD_LIST)


class _Entry:
    __slots__ = ("event", "request", "result", "cancel", "name", "done", "abandoned",
                 "delivered")

    def __init__(self, native: _Native, name: str):
        self.event = threading.Event()
        self.request = native.DNS_QUERY_REQUEST()
        self.result = native.DNS_QUERY_RESULT()
        self.cancel = native.DNS_QUERY_CANCEL()
        self.name = ctypes.create_unicode_buffer(name)
        self.done = False
        self.abandoned = False
        self.delivered = None


_lock = threading.Lock()
_pending: dict[int, _Entry] = {}
_ids = itertools.count(1)
_native: _Native | None = None
_native_error: str | None = None


def _get_native() -> _Native:
    global _native, _native_error
    with _lock:
        if _native is None and _native_error is None:
            try:
                _native = _Native()
            except Exception as exc:  # missing dnsapi export, non-Windows
                _native_error = type(exc).__name__
        if _native is None:
            raise OSError("dnsapi_unavailable:" + str(_native_error))
        return _native


def _on_complete(context, results) -> None:
    """Thread-pool completion. Must never raise into native code."""
    try:
        key = int(context or 0)
        with _lock:
            entry = _pending.get(key)
            if entry is None:
                return
            if entry.abandoned:
                _pending.pop(key, None)
                orphan = True
            else:
                entry.delivered = results
                entry.done = True
                orphan = False
        if orphan:
            head = results.contents.pQueryRecords if results else entry.result.pQueryRecords
            if _native is not None:
                _native.release(head)
        else:
            entry.event.set()
    except BaseException:
        pass


def _shutdown() -> None:
    native = _native
    if native is None:
        return
    with _lock:
        entries = [e for e in _pending.values() if not e.done]
    for entry in entries:
        try:
            native.cancel(ctypes.byref(entry.cancel))
        except Exception:
            pass
    deadline = time.monotonic() + 1.0
    for entry in entries:
        entry.event.wait(max(0.0, deadline - time.monotonic()))


atexit.register(_shutdown)


class WindowsResolver:
    """Backend running DnsQueryEx; tests substitute a fake with the same query()."""

    def supported(self) -> bool:
        return sys.platform == "win32"

    def query(self, name: str, qtype: int, timeout: float, options: int = DNS_QUERY_STANDARD):
        """Return (status, records). Raises Busy, Timeout or OSError."""
        native = _get_native()
        with _lock:
            if sum(1 for e in _pending.values()) >= MAX_PENDING:
                raise Busy()
            key = next(_ids)
            entry = _Entry(native, name)
            _pending[key] = entry
        req = entry.request
        req.Version = DNS_QUERY_REQUEST_VERSION1
        req.QueryName = ctypes.cast(entry.name, ctypes.c_wchar_p)
        req.QueryType = qtype
        req.QueryOptions = options
        req.pDnsServerList = None
        req.InterfaceIndex = 0
        req.pQueryCompletionCallback = native.callback_ptr
        req.pQueryContext = key
        entry.result.Version = DNS_QUERY_RESULTS_VERSION1
        try:
            status = int(native.query_ex(ctypes.byref(req), ctypes.byref(entry.result),
                                         ctypes.byref(entry.cancel)))
        except Exception:
            with _lock:
                _pending.pop(key, None)
            raise
        if status != DNS_REQUEST_PENDING:
            # Completed synchronously: results are in our structure, no callback follows.
            with _lock:
                _pending.pop(key, None)
            return self._collect(native, status, entry.result.pQueryRecords)
        if not entry.event.wait(timeout):
            try:
                native.cancel(ctypes.byref(entry.cancel))
            except Exception:
                pass
            entry.event.wait(CANCEL_GRACE_S)
            with _lock:
                if not entry.done:
                    entry.abandoned = True        # callback frees and forgets it later
                    raise Timeout()
                _pending.pop(key, None)
            self._release_delivered(native, entry)
            raise Timeout()
        with _lock:
            _pending.pop(key, None)
        delivered = entry.delivered
        result = delivered.contents if delivered else entry.result
        return self._collect(native, int(result.QueryStatus), result.pQueryRecords)

    @staticmethod
    def _release_delivered(native: _Native, entry: _Entry) -> None:
        delivered = entry.delivered
        head = delivered.contents.pQueryRecords if delivered else entry.result.pQueryRecords
        native.release(head)

    @staticmethod
    def _collect(native: _Native, status: int, head):
        try:
            return status, native.records(head)
        finally:
            native.release(head)


backend: Any = WindowsResolver()


def pending_count() -> int:
    with _lock:
        return len(_pending)


def system_dns(domain: str, timeout: float = 2.0, *, qtype: str = "A") -> Result:
    """Resolve domain through the Windows DNS Client (cache, hosts, configured servers)."""
    details: dict[str, Any] = {"path": "System", "index": None, "resolver": "windows",
                               "qtype": None, "domain": None, "rcode": None, "answers": [],
                               "ttl": None}
    try:
        seconds = float(timeout)
        if not seconds > 0:
            raise ValueError
    except (TypeError, ValueError):
        details["reason"] = "invalid_timeout"
        return Result("PROBE_ERROR", None, "UNVERIFIED", details)
    seconds = min(seconds, 30.0)
    details["timeout_s"] = round(seconds, 3)
    if not isinstance(qtype, str) or qtype.upper() not in _dnswire.QTYPES:
        details["reason"] = "unsupported_qtype"
        return Result("PROBE_ERROR", None, "UNVERIFIED", details)
    qname = qtype.upper()
    try:
        _wire, labels = _dnswire.encode_name(domain)
    except ValueError:
        details["reason"] = "invalid_domain"
        return Result("PROBE_ERROR", None, "UNVERIFIED", details)
    name = _dnswire.display_name(labels)
    details.update(qtype=qname, domain=name)
    if not backend.supported():
        details["reason"] = "unsupported_platform"
        return Result("PROBE_ERROR", None, "UNVERIFIED", details)
    want = _dnswire.QTYPES[qname]
    started = time.monotonic()
    try:
        status, records = backend.query(name, want, seconds)
    except Busy:
        details["reason"] = "resolver_busy"
        return Result("PROBE_ERROR", None, "UNVERIFIED", details)
    except Timeout:
        details["reason"] = "timeout"
        return Result("TIMEOUT", None, "PARTIALLY_VERIFIED", details)
    except Exception as exc:
        details["reason"] = "resolver_unavailable"
        details["error"] = type(exc).__name__
        return Result("PROBE_ERROR", None, "UNVERIFIED", details)
    latency = round((time.monotonic() - started) * 1000.0, 3)
    details["status"] = status
    outcome, rcode, reason = _STATUS.get(
        status, ("DNS_FAILURE" if 9000 <= status < 10000 else "PROBE_ERROR", None,
                 "status_" + str(status)))
    details["rcode"] = rcode
    answers: list[str] = []
    ttls: list[int] = []
    cnames = 0
    for rtype, ttl, section, data, _name in records:
        if section not in ANSWER_SECTIONS:
            continue
        if rtype == 5:
            cnames += 1
            ttls.append(ttl)
        elif rtype == want and len(data) == (4 if want == 1 else 16):
            ip = str(ipaddress.IPv4Address(data) if want == 1 else ipaddress.IPv6Address(data))
            ttls.append(ttl)
            if ip not in answers:
                answers.append(ip)
    details["answers"] = answers[:_dnswire.MAX_ANSWERS_REPORTED]
    details["cnames"] = cnames
    if answers:
        details["ttl"] = min(ttls)
    if outcome == "SUCCESS" and not answers:
        outcome, reason = "DNS_FAILURE", "nodata"
    if reason:
        details["reason"] = reason
    if outcome == "PROBE_ERROR":
        return Result(outcome, None, "UNVERIFIED", details)
    return Result(outcome, None if outcome == "TIMEOUT" else latency, "PARTIALLY_VERIFIED",
                  details)
