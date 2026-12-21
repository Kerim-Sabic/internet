"""Interface counters (GetIfEntry2Ex, MibIfEntryNormal) and NDIS link state."""
from __future__ import annotations

import time

from . import _ctypes as t
from ._records import NativeError, NativeUnavailable


def _utc_ms() -> int:
    return time.time_ns() // 1_000_000


def _mbps(bps: int) -> float | None:
    if not bps or bps >= 0xFFFFFFFFFFFFFFFF:
        return None
    return round(bps / 1_000_000, 3)


def counters(adapter, backend) -> dict:
    index = int(getattr(adapter, "index", 0) or 0)
    if index <= 0:
        return {"error": "no_interface"}
    try:
        row = backend.if_entry(index, statistics=True)
    except NativeUnavailable:
        return {"error": "native_unavailable"}
    except NativeError as exc:
        return {"error": "permission_denied" if exc.permission else "api_error",
                "code": exc.code, "api": exc.api}
    read_ms, mono_ms = _utc_ms(), time.monotonic_ns() / 1e6
    if row is None:
        return {"error": "interface_not_found", "index": index}
    guid = (getattr(adapter, "guid", "") or "").upper()
    if guid and row.guid.upper() != guid:
        # the index now belongs to another interface (hot-plug / reinstall)
        return {"error": "identity_changed", "index": index, "guid": row.guid.upper()}
    s = row.stats or {}
    out = {
        "index": index, "guid": row.guid.upper(), "read_ms": read_ms,
        "mono_ms": round(mono_ms, 3),
        "rx_bytes": s.get("InOctets"), "tx_bytes": s.get("OutOctets"),
        "rx_packets": s.get("InUcastPkts", 0) + s.get("InNUcastPkts", 0),
        "tx_packets": s.get("OutUcastPkts", 0) + s.get("OutNUcastPkts", 0),
        "rx_unicast_packets": s.get("InUcastPkts"), "tx_unicast_packets": s.get("OutUcastPkts"),
        "rx_errors": s.get("InErrors"), "tx_errors": s.get("OutErrors"),
        "rx_discards": s.get("InDiscards"), "tx_discards": s.get("OutDiscards"),
        "rx_unknown_protocols": s.get("InUnknownProtos"), "tx_queue": s.get("OutQLen"),
        "rx_mbps": _mbps(row.rx_speed_bps), "tx_mbps": _mbps(row.tx_speed_bps),
        "speed_mbps": _mbps(row.rx_speed_bps),
        "oper_status": t.IF_OPER_STATUS.get(row.oper_status, str(row.oper_status)),
        "media_connect": t.MEDIA_CONNECT_STATE.get(row.media_connect, str(row.media_connect)),
    }
    try:
        link = backend.link_state(row.guid)
    except (NativeError, AttributeError) as exc:
        out["duplex_unavailable"] = getattr(exc, "code", None)
    else:
        if link.get("duplex") in ("full", "half"):
            out["duplex"] = link["duplex"]
        out["ndis_media_connect"] = link.get("media_connect")
    return out
