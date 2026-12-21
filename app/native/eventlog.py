"""Windows event log facts that explain network changes.

One structured query per channel (EvtQuery, forward, time filtered), rendered as
event XML and reduced to an allow-list of fields per (provider, event id):
numbers, booleans, GUIDs and timestamps. Message text, SSIDs, profile names,
MAC addresses, user/identity names, device instance IDs, process names and the
computer name are never copied. A channel that cannot be read produces a
``category: "source_error"`` entry instead of silently returning nothing.
"""
from __future__ import annotations

import ipaddress
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from . import _ctypes as t
from ._records import NativeError, NativeUnavailable

NS = "{http://schemas.microsoft.com/win/2004/08/events/event}"
NET_CLASS = "{4D36E972-E325-11CE-BFC1-08002BE10318}"
MAX_LOOKBACK_MS = 7 * 24 * 3600 * 1000
SHORT_WINDOW_MS = 6 * 3600 * 1000      # time-only query up to this window
SHORT_RAW_LIMIT = 1000                 # raw events read before falling back
SOURCE = "VeraNOC.native"

# kinds: int, bool, guid, time, label
WLAN_IFACE = ("InterfaceGuid", "interface_guid", "guid")
WLAN_DEV = ("DeviceGuid", "interface_guid", "guid")
CONN = ("ConnectionId", "connection_id", "int")


def F(*specs):
    return tuple(specs)


# (provider, event id) -> (category, fields, constant data)
CATALOG: dict[tuple[str, int], tuple[str, tuple, dict]] = {
    # sleep / resume / power
    ("Microsoft-Windows-Kernel-Power", 42): ("sleep", F(("TargetState", "target_state", "int"),
        ("EffectiveState", "effective_state", "int"), ("Reason", "reason", "int")), {}),
    ("Microsoft-Windows-Kernel-Power", 107): ("resume", F(("TargetState", "target_state", "int"),
        ("EffectiveState", "effective_state", "int"),
        ("WakeFromState", "wake_from_state", "int")), {}),
    ("Microsoft-Windows-Kernel-Power", 506): ("sleep", F(("Reason", "reason", "int")),
                                              {"modern_standby": True}),
    ("Microsoft-Windows-Kernel-Power", 507): ("resume", F(("Reason", "reason", "int"),
        ("DurationInUs", "duration_us", "int"),
        ("DisconnectedStandby", "disconnected_standby", "bool"),
        ("AoAcCompliantNic", "aoac_compliant_nic", "bool")), {"modern_standby": True}),
    ("Microsoft-Windows-Kernel-Power", 172): ("standby_connectivity", F(
        ("State", "state", "int"), ("Reason", "reason", "int")), {}),
    ("Microsoft-Windows-Kernel-Power", 41): ("unexpected_restart", F(
        ("BugcheckCode", "bugcheck_code", "int"), ("SleepInProgress", "sleep_in_progress", "int"),
        ("ConnectedStandbyInProgress", "standby_in_progress", "bool")), {}),
    ("Microsoft-Windows-Kernel-Power", 109): ("shutdown", F(), {}),
    ("Microsoft-Windows-Kernel-Power", 105): ("power_source", F(("AcOnline", "ac_online", "bool")),
                                              {}),
    ("Microsoft-Windows-Power-Troubleshooter", 1): ("resume", F(
        ("SleepTime", "sleep_ms", "time"), ("WakeTime", "wake_ms", "time"),
        ("WakeSourceType", "wake_source_type", "int")), {"wake_report": True}),
    # clock
    ("Microsoft-Windows-Kernel-General", 1): ("clock", F(("NewTime", "new_ms", "time"),
        ("OldTime", "old_ms", "time"), ("TimeDeltaInMs", "delta_ms", "int"),
        ("Reason", "reason", "int")), {}),
    ("Microsoft-Windows-Kernel-General", 24): ("timezone", F(("CurrentBias", "bias_minutes",
                                                                "int")), {}),
    ("Microsoft-Windows-Kernel-General", 12): ("boot", F(), {}),
    ("Microsoft-Windows-Kernel-General", 13): ("shutdown", F(), {}),
    ("Microsoft-Windows-Time-Service", 35): ("clock_sync", F(
        ("CurrentStratumNumber", "stratum", "int")), {}),
    ("Microsoft-Windows-Time-Service", 37): ("clock_sync", F(), {}),
    ("Microsoft-Windows-Time-Service", 129): ("clock_sync_error", F(), {}),
    ("Microsoft-Windows-Time-Service", 134): ("clock_sync_error", F(), {}),
    ("Microsoft-Windows-Time-Service", 261): ("clock", F(("NewTime", "new_ms", "time"),
        ("OldTime", "old_ms", "time")), {"by_time_service": True}),
    # NIC driver / NDIS
    ("Microsoft-Windows-NDIS", 10400): ("driver_reset", F(("IfGuid", "interface_guid", "guid"),
        ("IfIndex", "index", "int"), ("ResetReason", "reset_reason", "int"),
        ("ResetCount", "reset_count", "int")), {}),
    ("Microsoft-Windows-NDIS", 10317): ("driver_event", F(("IfGuid", "interface_guid", "guid"),
        ("IfIndex", "index", "int"), ("MiniportEventEnum", "miniport_event", "int")), {}),
    # TCP/IP stack
    ("Tcpip", 4199): ("address_conflict", F(), {}),
    ("Tcpip", 4231): ("port_exhaustion", F(), {"protocol": "tcp"}),
    ("Tcpip", 4266): ("port_exhaustion", F(), {"protocol": "udp"}),
    ("Tcpip", 4227): ("endpoint_reuse", F(), {"protocol": "tcp"}),
    # WLAN service
    ("Microsoft-Windows-WLAN-AutoConfig", 4000): ("wlan_service", F(), {"running": True}),
    ("Microsoft-Windows-WLAN-AutoConfig", 4001): ("wlan_service", F(), {"running": False}),
    ("Microsoft-Windows-WLAN-AutoConfig", 4003): ("wlan_recovery", F(
        ("Event", "recovery_type", "int"), ("ErrorCode", "error_code", "int"),
        ("ChangeReason", "trigger_reason", "int"), ("IpFamily", "ip_family", "int")), {}),
    ("Microsoft-Windows-WLAN-AutoConfig", 8000): ("wlan_connecting", F(WLAN_IFACE, CONN), {}),
    ("Microsoft-Windows-WLAN-AutoConfig", 8001): ("wlan_connected", F(WLAN_IFACE, CONN,
        ("PHYType", "phy_type", "label"), ("AuthenticationAlgorithm", "auth", "label"),
        ("CipherAlgorithm", "cipher", "label"), ("OnexEnabled", "onex", "bool")), {}),
    ("Microsoft-Windows-WLAN-AutoConfig", 8002): ("wlan_connect_failed", F(WLAN_IFACE, CONN,
        ("ReasonCode", "reason_code", "int"), ("RSSI", "rssi_dbm", "int")), {}),
    ("Microsoft-Windows-WLAN-AutoConfig", 8003): ("wlan_disconnected", F(WLAN_IFACE, CONN,
        ("ReasonCode", "reason_code", "int")), {}),
    ("Microsoft-Windows-WLAN-AutoConfig", 11000): ("wlan_association_started", F(WLAN_DEV, CONN),
                                                   {}),
    ("Microsoft-Windows-WLAN-AutoConfig", 11001): ("wlan_associated", F(WLAN_DEV, CONN,
        ("MgmtFrameProtection", "mgmt_frame_protection", "bool")), {}),
    ("Microsoft-Windows-WLAN-AutoConfig", 11002): ("wlan_association_failed", F(WLAN_DEV, CONN,
        ("ReasonCode", "reason_code", "int"), ("Dot11StatusCode", "dot11_status", "int"),
        ("RSSI", "rssi_dbm", "int")), {}),
    ("Microsoft-Windows-WLAN-AutoConfig", 11004): ("wlan_security_stopped", F(WLAN_DEV, CONN,
        ("SecurityHintCode", "security_hint", "int")), {}),
    ("Microsoft-Windows-WLAN-AutoConfig", 11005): ("wlan_auth_succeeded", F(WLAN_DEV, CONN), {}),
    ("Microsoft-Windows-WLAN-AutoConfig", 11006): ("wlan_auth_failed", F(WLAN_DEV, CONN,
        ("ReasonCode", "reason_code", "int"), ("ErrorCode", "error_code", "int")), {}),
    ("Microsoft-Windows-WLAN-AutoConfig", 11010): ("wlan_auth_started", F(WLAN_DEV, CONN), {}),
    ("Microsoft-Windows-WLAN-AutoConfig", 12011): ("wlan_8021x_started", F(WLAN_DEV, CONN), {}),
    ("Microsoft-Windows-WLAN-AutoConfig", 12012): ("wlan_8021x_succeeded", F(WLAN_DEV, CONN), {}),
    ("Microsoft-Windows-WLAN-AutoConfig", 12013): ("wlan_8021x_failed", F(WLAN_DEV, CONN,
        ("ReasonCode", "reason_code", "int"), ("ErrorCode", "error_code", "int"),
        ("EAPReasonCode", "eap_reason_code", "int"), ("EAPErrorCode", "eap_error_code", "int")),
        {}),
    ("Microsoft-Windows-WLAN-AutoConfig", 12014): ("wlan_8021x_restarted", F(WLAN_DEV, CONN), {}),
    # DHCP
    ("Microsoft-Windows-Dhcp-Client", 1000): ("dhcp_lease_lost", F(), {"family": 4}),
    ("Microsoft-Windows-Dhcp-Client", 1001): ("dhcp_no_address", F(
        ("StatusCode", "status_code", "int")), {"family": 4}),
    ("Microsoft-Windows-Dhcp-Client", 1002): ("dhcp_nack", F(), {"family": 4}),
    ("Microsoft-Windows-Dhcp-Client", 1003): ("dhcp_renew_failed", F(
        ("StatusCode", "status_code", "int")), {"family": 4}),
    ("Microsoft-Windows-Dhcp-Client", 1005): ("dhcp_address_conflict", F(), {"family": 4}),
    ("Microsoft-Windows-Dhcp-Client", 1006): ("dhcp_autoconfig_failed", F(
        ("StatusCode", "status_code", "int")), {"family": 4}),
    ("Microsoft-Windows-DHCPv6-Client", 1000): ("dhcp_lease_lost", F(
        ("InterfaceGUID", "interface_guid", "guid")), {"family": 6}),
    ("Microsoft-Windows-DHCPv6-Client", 1003): ("dhcp_renew_failed", F(
        ("StatusCode", "status_code", "int")), {"family": 6}),
    ("Microsoft-Windows-DHCPv6-Client", 1005): ("dhcp_address_conflict", F(
        ("InterfaceGUID", "interface_guid", "guid")), {"family": 6}),
    ("Microsoft-Windows-DHCPv6-Client", 1006): ("ra_flags_changed", F(
        ("InterfaceId", "index", "int"), ("Flag1", "managed", "bool"),
        ("Flag2", "other_config", "bool")), {"family": 6}),
    # network profile (names/descriptions are never copied)
    ("Microsoft-Windows-NetworkProfile", 10000): ("network_connected", F(
        ("Type", "type", "int"), ("State", "state", "int"), ("Category", "category_code", "int")),
        {}),
    ("Microsoft-Windows-NetworkProfile", 10001): ("network_disconnected", F(
        ("Type", "type", "int"), ("State", "state", "int"), ("Category", "category_code", "int")),
        {}),
    ("Microsoft-Windows-NetworkProfile", 4004): ("network_state_change", F(
        ("NetworkConnectivityLevelChanged", "connectivity_changed", "bool"),
        ("NewInternetConnectionProfile", "new_internet_profile", "bool"),
        ("ConnectionCostChanged", "cost_changed", "bool")), {}),
    # wired link (only logged while the Wired AutoConfig service runs)
    ("Microsoft-Windows-Wired-AutoConfig", 15500): ("link_down", F(
        ("InterfaceGuid", "interface_guid", "guid")), {}),
    ("Microsoft-Windows-Wired-AutoConfig", 15501): ("link_up", F(
        ("InterfaceGuid", "interface_guid", "guid")), {}),
    # device hot-plug and docking (only network-class or dock devices are kept)
    ("Microsoft-Windows-Kernel-PnP", 400): ("hotplug", F(("Status", "status", "int")),
                                            {"action": "configured"}),
    ("Microsoft-Windows-Kernel-PnP", 410): ("hotplug", F(("Status", "status", "int"),
                                                         ("Problem", "problem", "int")),
                                            {"action": "started"}),
    ("Microsoft-Windows-Kernel-PnP", 420): ("hotplug", F(("Status", "status", "int"),
                                                         ("Problem", "problem", "int")),
                                            {"action": "deleted"}),
}

CHANNELS: dict[str, tuple[str, ...]] = {
    "System": ("Microsoft-Windows-Kernel-Power", "Microsoft-Windows-Power-Troubleshooter",
               "Microsoft-Windows-Kernel-General", "Microsoft-Windows-Time-Service",
               "Microsoft-Windows-NDIS", "Tcpip", "Microsoft-Windows-WLAN-AutoConfig"),
    "Microsoft-Windows-WLAN-AutoConfig/Operational": ("Microsoft-Windows-WLAN-AutoConfig",),
    "Microsoft-Windows-Dhcp-Client/Admin": ("Microsoft-Windows-Dhcp-Client",),
    "Microsoft-Windows-Dhcpv6-Client/Admin": ("Microsoft-Windows-DHCPv6-Client",),
    "Microsoft-Windows-NetworkProfile/Operational": ("Microsoft-Windows-NetworkProfile",),
    "Microsoft-Windows-Wired-AutoConfig/Operational": ("Microsoft-Windows-Wired-AutoConfig",),
    "Microsoft-Windows-Kernel-PnP/Configuration": ("Microsoft-Windows-Kernel-PnP",),
    "Microsoft-Windows-Time-Service/Operational": ("Microsoft-Windows-Time-Service",),
}
# which ids may come from which channel (WLAN-AutoConfig and Time-Service write to two)
CHANNEL_IDS = {
    ("System", "Microsoft-Windows-WLAN-AutoConfig"): (4000, 4001, 4003),
    ("System", "Microsoft-Windows-Time-Service"): (35, 37, 129, 134),
    ("Microsoft-Windows-WLAN-AutoConfig/Operational", "Microsoft-Windows-WLAN-AutoConfig"):
        (8000, 8001, 8002, 8003, 11000, 11001, 11002, 11004, 11005, 11006, 11010, 12011, 12012,
         12013, 12014),
    ("Microsoft-Windows-Time-Service/Operational", "Microsoft-Windows-Time-Service"): (261,),
}


def ids_for(channel: str, provider: str) -> tuple[int, ...]:
    if (channel, provider) in CHANNEL_IDS:
        return CHANNEL_IDS[(channel, provider)]
    return tuple(sorted(i for (p, i) in CATALOG if p == provider))


def iso_utc(ms: int) -> str:
    dt = datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (ms % 1000)


def build_query(channel: str, since_ms: int, by_provider: bool = True) -> str:
    """Structured query for one channel.

    by_provider=False: one time-only Select (one pass over the log; cheap for
    short windows, filtering happens in Python). by_provider=True: one Select
    per provider with its event ids (a single combined XPath is rejected by the
    event log service as too complex, error 15001).
    """
    since = iso_utc(since_ms)
    time_expr = f"TimeCreated[@SystemTime&gt;='{since}']"
    if not by_provider:
        selects = [f"<Select Path=\"{channel}\">*[System[{time_expr}]]</Select>"]
    else:
        selects = []
        for provider in CHANNELS[channel]:
            ids = ids_for(channel, provider)
            if not ids:
                continue
            id_expr = " or ".join(f"EventID={i}" for i in ids)
            selects.append(
                f"<Select Path=\"{channel}\">*[System[Provider[@Name='{provider}'] and "
                f"({id_expr}) and {time_expr}]]</Select>")
    return (f"<QueryList><Query Id=\"0\" Path=\"{channel}\">" + "".join(selects) +
            "</Query></QueryList>")


_TIME = re.compile(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?Z?$")


def parse_time_ms(text: str) -> int | None:
    m = _TIME.match((text or "").replace("‎", "").replace("‏", "").strip())
    if not m:
        return None
    y, mo, d, h, mi, s, frac = m.groups()
    try:
        dt = datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), tzinfo=timezone.utc)
    except ValueError:
        return None
    ms = int((frac or "0")[:3].ljust(3, "0"))
    return int(dt.timestamp()) * 1000 + ms


def _convert(kind: str, text: str | None):
    if text is None:
        return None
    text = text.strip()
    if kind == "int":
        try:
            return int(text, 0)
        except ValueError:
            try:
                return int(text)
            except ValueError:
                return None
    if kind == "bool":
        low = text.lower()
        if low in ("true", "1"):
            return True
        if low in ("false", "0"):
            return False
        return None
    if kind == "guid":
        m = re.fullmatch(r"\{?([0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-"
                         r"[0-9A-Fa-f]{12})\}?", text)
        return "{" + m.group(1).upper() + "}" if m else None
    if kind == "time":
        return parse_time_ms(text)
    if kind == "label":
        return text if re.fullmatch(r"[A-Za-z0-9 ._:/+()-]{1,40}", text) else None
    return None


def parse_xml(xml_text: str) -> dict | None:
    """Pull System fields and EventData values out of one rendered event."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    system = root.find(f"{NS}System")
    if system is None:
        return None
    provider = system.find(f"{NS}Provider")
    event_id = system.find(f"{NS}EventID")
    created = system.find(f"{NS}TimeCreated")
    record = system.find(f"{NS}EventRecordID")
    channel = system.find(f"{NS}Channel")
    level = system.find(f"{NS}Level")
    named, positional = {}, []
    data = root.find(f"{NS}EventData")
    if data is not None:
        for item in data.findall(f"{NS}Data"):
            name = item.get("Name")
            if name:
                named[name] = item.text
            else:
                positional.append(item.text)
    try:
        eid = int((event_id.text or "").strip()) if event_id is not None else None
    except ValueError:
        eid = None
    return {
        "provider": provider.get("Name") if provider is not None else None,
        "event_id": eid,
        "timestamp_ms": parse_time_ms(created.get("SystemTime")) if created is not None else None,
        "record_id": int(record.text) if record is not None and (record.text or "").isdigit()
        else None,
        "channel": channel.text if channel is not None else None,
        "level": int(level.text) if level is not None and (level.text or "").isdigit() else None,
        "named": named, "positional": positional,
    }


def _bus(instance_id: str | None) -> str | None:
    if not instance_id:
        return None
    head = instance_id.split("\\", 1)[0].upper()
    return head if re.fullmatch(r"[A-Z0-9_]{1,16}", head) else None


def sanitize(raw: dict) -> dict | None:
    """Map a parsed event onto the allow-list. None when the event is not wanted."""
    key = (raw.get("provider"), raw.get("event_id"))
    spec = CATALOG.get(key)
    if spec is None or raw.get("timestamp_ms") is None:
        return None
    category, fields, constant = spec
    named = raw.get("named") or {}
    data = dict(constant)
    for xml_name, out_key, kind in fields:
        value = _convert(kind, named.get(xml_name))
        if value is not None:
            data[out_key] = value
    if key[0] == "Microsoft-Windows-Kernel-PnP":
        cls = _convert("guid", named.get("ClassGuid"))
        instance = named.get("DeviceInstanceId") or ""
        if instance.upper().startswith("ACPI\\PNP0C15"):
            category, data["device_class"] = "dock", "dock"
        elif cls == NET_CLASS:
            data["device_class"] = "net"
        else:
            return None
        bus = _bus(instance)
        if bus:
            data["bus"] = bus
    if key == ("Tcpip", 4199):
        for value in raw.get("positional") or ():
            try:
                data["address"] = str(ipaddress.ip_address((value or "").strip()))
                break
            except ValueError:
                continue
    return {"timestamp_ms": raw["timestamp_ms"], "provider": key[0], "event_id": key[1],
            "category": category, "channel": raw.get("channel"),
            "record_id": raw.get("record_id"), "level": raw.get("level"), "data": data}


def mark_roams(items: list[dict]) -> None:
    """Association success on a connection that is already up = reassociation (roam).

    Evidence: same WLAN ConnectionId saw 8001 (connected) earlier in this result
    and no 8003 (disconnected) since. Only events within the query window count.
    """
    live: set[tuple] = set()
    for item in items:
        if item["provider"] != "Microsoft-Windows-WLAN-AutoConfig":
            continue
        d = item["data"]
        conn = (d.get("interface_guid"), d.get("connection_id"))
        if item["event_id"] == 8001:
            live.add(conn)
        elif item["event_id"] in (8003, 8002):
            live.discard(conn)
        elif item["event_id"] == 11001 and conn in live and conn[1] is not None:
            item["category"] = "wlan_roam"
            d["evidence"] = "reassociation_same_connection"


def _source_error(now_ms: int, channel: str, error: str, code: int | None) -> dict:
    return {"timestamp_ms": now_ms, "provider": SOURCE, "event_id": 0,
            "category": "source_error", "channel": channel, "record_id": None, "level": 3,
            "data": {"error": error, "code": code}}


def _error_name(code: int) -> str:
    if code == t.ERROR_ACCESS_DENIED:
        return "permission_denied"
    if code == t.ERROR_EVT_CHANNEL_NOT_FOUND:
        return "channel_not_found"
    return "query_error"


def events(since_ms: int, backend, *, now_ms: int | None = None, limit: int = 200,
           per_channel: int = 400) -> list[dict]:
    """Events since ``since_ms`` (UTC ms), oldest first, source errors first.

    Lookback is capped at 7 days. Results are capped at ``limit``; when a cap
    hits, a source_error entry with error "truncated" says so.
    """
    now_ms = int(now_ms if now_ms is not None else time.time_ns() // 1_000_000)
    try:
        since_ms = int(since_ms)
    except (TypeError, ValueError):
        since_ms = 0
    since_ms = max(since_ms, now_ms - MAX_LOOKBACK_MS)
    errors, items = [], []
    short = now_ms - since_ms <= SHORT_WINDOW_MS
    for channel in CHANNELS:
        try:
            texts, truncated = [], True
            if short:   # one cheap pass; fall back when the window is busy
                texts, truncated = backend.query_events(build_query(channel, since_ms, False),
                                                        SHORT_RAW_LIMIT)
            if truncated:
                texts, truncated = backend.query_events(build_query(channel, since_ms, True),
                                                        per_channel)
        except NativeUnavailable:
            return [_source_error(now_ms, "*", "native_unavailable", None)]
        except NativeError as exc:
            errors.append(_source_error(now_ms, channel, _error_name(exc.code), exc.code))
            continue
        if truncated:
            errors.append(_source_error(now_ms, channel, "truncated", None))
        for text in texts:
            raw = parse_xml(text)
            item = sanitize(raw) if raw else None
            if item is not None and item["timestamp_ms"] >= since_ms:
                items.append(item)
    items.sort(key=lambda e: (e["timestamp_ms"], e["channel"] or "", e["record_id"] or 0))
    mark_roams(items)
    room = max(0, limit - len(errors))
    if len(items) > room:
        errors.append(_source_error(now_ms, "*", "truncated", None))
        room = max(0, limit - len(errors))
        items = items[-room:] if room else []
    return errors + items
