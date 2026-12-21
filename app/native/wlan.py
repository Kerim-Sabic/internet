"""Wi-Fi state from the Native Wifi API, only values the API offers directly.

* state            WlanEnumInterfaces isState
* ssid/bssid/profile/phy/auth/cipher/quality/rx/tx
                   WlanQueryInterface(wlan_intf_opcode_current_connection).
                   Windows 11 returns ERROR_ACCESS_DENIED here without location
                   consent; that is reported as error "permission_denied" and
                   nothing is filled in from other sources.
* channel          wlan_intf_opcode_channel_number (ULONG)
* rssi_dbm         wlan_intf_opcode_rssi (LONG, dBm)
* link_quality/links  wlan_intf_opcode_realtime_connection_quality, where the
                   system supports it (no location access needed per Microsoft).

No scans (WlanScan) and no BSS-list reads are made; nothing is derived (RSSI is
never computed from quality, channel never from frequency).
"""
from __future__ import annotations

from . import _ctypes as t
from ._records import NativeError, NativeUnavailable

SERVICE_CODES = {t.ERROR_SERVICE_NOT_ACTIVE, t.ERROR_SERVICE_DOES_NOT_EXIST}
NOT_SUPPORTED_CODES = {t.ERROR_NOT_SUPPORTED, t.ERROR_INVALID_PARAMETER}
LOCATION_HINT = ("Windows withholds SSID/BSSID/rates without location access "
                 "(Settings > Privacy & security > Location, desktop apps)")


def _error_name(exc: NativeError) -> str:
    if exc.code in SERVICE_CODES:
        return "wlan_service_unavailable"
    if exc.permission:
        return "permission_denied"
    return "wlan_error"


def decode_ssid(raw: bytes) -> tuple[str, bool]:
    """(text, is_hex). SSIDs are octets; non-UTF-8 ones are shown as hex."""
    try:
        return raw.decode("utf-8"), False
    except UnicodeDecodeError:
        return raw.hex(), True


def _consent(backend) -> str:
    fn = getattr(backend, "location_consent", None)
    if fn is None:
        return "unknown"
    try:
        return fn()
    except Exception:
        return "unknown"


def read(backend, guid: str, quality: bool = True) -> dict:
    """Snapshot for one WLAN interface. Never raises for API failures."""
    out: dict = {"interface_guid": guid.upper(), "state": None}
    try:
        interfaces = backend.wlan_interfaces()
    except NativeUnavailable:
        out["error"] = "native_unavailable"
        return out
    except NativeError as exc:
        out.update(error=_error_name(exc), code=exc.code)
        return out
    match = next((i for i in interfaces if i.guid.upper() == guid.upper()), None)
    if match is None:
        out["error"] = "not_a_wlan_interface"
        return out
    out["state"] = t.WLAN_INTERFACE_STATE.get(match.state, str(match.state))
    if match.state != t.WLAN_STATE_CONNECTED:
        return out

    consent = _consent(backend)
    out["location_consent"] = consent
    try:
        if consent == "deny":
            # Windows would refuse anyway; skipping avoids a consent prompt / audit entry
            raise NativeError("location_consent", t.ERROR_ACCESS_DENIED, "location access off")
        c = backend.wlan_connection(guid)
    except NativeError as exc:
        if exc.code == t.ERROR_INVALID_STATE:        # disconnected between the two calls
            out["state"] = "disconnected"
            return out
        out.update(error=_error_name(exc), code=exc.code)
        if exc.permission:
            out.update(permission="location", hint=LOCATION_HINT)
    else:
        ssid, is_hex = decode_ssid(c.ssid)
        out.update({
            "state": t.WLAN_INTERFACE_STATE.get(c.state, str(c.state)),
            "ssid": ssid, "ssid_hex": is_hex, "bssid": c.bssid, "profile": c.profile,
            "connection_mode": t.WLAN_CONNECTION_MODE.get(c.mode, str(c.mode)),
            "bss_type": t.DOT11_BSS_TYPE.get(c.bss_type, str(c.bss_type)),
            "phy_type": t.DOT11_PHY_TYPE.get(c.phy_type, str(c.phy_type)),
            "quality": c.signal_quality,
            # WLAN_ASSOCIATION_ATTRIBUTES rates: Microsoft Learn gives no unit; netsh
            # shows them as Mbps after dividing by 1000, i.e. the raw value is kbps.
            "rx_rate_kbps": c.rx_rate, "tx_rate_kbps": c.tx_rate,
            "rx_mbps": round(c.rx_rate / 1000, 1), "tx_mbps": round(c.tx_rate / 1000, 1),
            "security_enabled": c.security_enabled, "onex": c.onex_enabled,
            "auth": t.DOT11_AUTH_ALGO.get(c.auth_algorithm, str(c.auth_algorithm)),
            "cipher": t.DOT11_CIPHER_ALGO.get(c.cipher_algorithm, str(c.cipher_algorithm)),
        })
    if not quality:
        return out

    for key, fn in (("channel", backend.wlan_channel), ("rssi_dbm", backend.wlan_rssi)):
        try:
            out[key] = fn(guid)
        except NativeError as exc:
            out.setdefault("unavailable", {})[key] = exc.code
    try:
        rt = backend.wlan_realtime(guid)
    except NativeError as exc:
        out.setdefault("unavailable", {})["realtime"] = exc.code
    else:
        out["link_quality"] = rt.link_quality
        out["mlo"] = rt.mlo
        # per-link RSSI is dBm per Microsoft Learn; frequency/bandwidth units are
        # inconsistent in the documentation, so they stay raw
        out["links"] = rt.links
    return out


def wireless(adapter, backend) -> dict:
    if getattr(adapter, "path", None) != "Wi-Fi":
        return {"error": "not_wifi"}
    if not getattr(adapter, "guid", ""):
        return {"error": "no_interface"}
    out = read(backend, adapter.guid, quality=True)
    out["index"] = adapter.index
    return out
