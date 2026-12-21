"""Windows native network layer for VERA NOC (read-only except one ICMP echo).

Public API (board contract "Windows and probe contract"):

    discover() -> list[Adapter]
    route(adapter, destination, source) -> dict
    icmp(adapter, destination, timeout=0.8) -> Result
    counters(adapter) -> dict
    wireless(adapter) -> dict
    events(since_ms) -> list[dict]
    ChangeMonitor()  (push notification of interface/address/route changes)

Importing is safe on any platform; off Windows discover() raises
NativeUnavailable and every other call returns an error result. route() and
icmp() never raise. See documentation/NATIVE.md.
"""
from __future__ import annotations

import sys
import time

from app.model import Adapter, Result

from ._backend import get_backend, set_backend
from ._records import NativeError, NativeUnavailable
from . import changes as _changes
from . import stats as _counters
from . import discovery as _discovery
from . import eventlog as _events
from . import echo as _icmp
from . import routing as _routing
from . import wlan as _wlan

__all__ = ["discover", "route", "icmp", "counters", "wireless", "events", "ChangeMonitor",
           "NativeError", "NativeUnavailable", "available", "get_backend", "set_backend"]


def available() -> bool:
    """True when the Windows backend loaded (Windows with iphlpapi)."""
    return sys.platform == "win32" and getattr(get_backend(), "name", "") == "windows"


def discover(*, backend=None) -> list[Adapter]:
    """Physical Ethernet / Wi-Fi adapters, including down ones Windows still lists.

    Raises NativeError (an OSError; NativeUnavailable off Windows) when the
    interface table or address list cannot be read: that is a monitoring gap,
    never an empty result.
    """
    return _discovery.discover(backend or get_backend())


def route(adapter, destination: str, source: str, *, backend=None) -> dict:
    """GetBestRoute2 constrained to adapter.index and source. Never raises."""
    try:
        return _routing.route(adapter, destination, source, backend or get_backend())
    except Exception as exc:  # a bug here must not look like a network fact
        return {"ok": False, "index": getattr(adapter, "index", 0), "source": str(source),
                "next_hop": "", "reason": "internal_error", "error": type(exc).__name__}


def icmp(adapter, destination: str, timeout: float = 0.8, *, source: str | None = None,
         backend=None) -> Result:
    """One echo request from the adapter's own address. Never VERIFIED; never raises."""
    try:
        return _icmp.icmp(adapter, destination, timeout, backend or get_backend(),
                          source=source)
    except Exception as exc:
        return Result("PROBE_ERROR", None, "UNVERIFIED",
                      {"reason": "internal_error", "error": type(exc).__name__,
                       "destination": str(destination)})


def counters(adapter, *, backend=None) -> dict:
    """Interface statistics; {'error': ...} on failure. Never raises."""
    try:
        return _counters.counters(adapter, backend or get_backend())
    except Exception as exc:
        return {"error": "internal_error", "type": type(exc).__name__}


def wireless(adapter, *, backend=None) -> dict:
    """Wi-Fi details offered by the Native Wifi API. Never raises."""
    try:
        return _wlan.wireless(adapter, backend or get_backend())
    except Exception as exc:
        return {"error": "internal_error", "type": type(exc).__name__}


def events(since_ms: int, *, backend=None, limit: int = 200) -> list[dict]:
    """Network-relevant Windows events since since_ms (UTC ms). Never raises."""
    try:
        return _events.events(since_ms, backend or get_backend(), limit=limit)
    except Exception as exc:
        return [{"timestamp_ms": time.time_ns() // 1_000_000, "provider": _events.SOURCE, "event_id": 0,
                 "category": "source_error", "channel": "*", "record_id": None, "level": 2,
                 "data": {"error": "internal_error", "type": type(exc).__name__}}]


class ChangeMonitor(_changes.ChangeMonitor):
    def __init__(self, backend=None):
        super().__init__(backend or get_backend())
