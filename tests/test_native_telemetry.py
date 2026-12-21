"""app.native: wireless(), counters(), events() and ChangeMonitor with fakes."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

import pytest

from app import native
from app.model import Adapter
from app.native import _ctypes as t
from app.native import eventlog
from app.native._records import NativeError, WlanConnection, WlanInterface, WlanRealtime
from tests.test_native_support import ETH_GUID, WIFI_GUID, FakeBackend, if_row

WIFI = Adapter("Wi-Fi", index=7, guid=WIFI_GUID, up=True)
ETH = Adapter("Ethernet", index=12, guid=ETH_GUID, up=True)


def connected_wifi(fake=None, ssid=b"ExampleNet"):
    fake = fake or FakeBackend()
    fake.wlan_ifaces = [WlanInterface(WIFI_GUID, "Example Wireless Adapter", 1)]
    fake.wlan_conn[WIFI_GUID] = WlanConnection(
        state=1, mode=0, profile="ExampleProfile", ssid=ssid, bss_type=1,
        bssid="02:11:22:33:44:55", phy_type=10, signal_quality=72, rx_rate=1201000,
        tx_rate=864700, security_enabled=True, onex_enabled=False, auth_algorithm=9,
        cipher_algorithm=4)
    fake.wlan_chan[WIFI_GUID] = 36
    fake.wlan_rssi_v[WIFI_GUID] = -61
    fake.wlan_rt[WIFI_GUID] = WlanRealtime(phy_type=10, link_quality=70, rx_rate=1, tx_rate=1,
                                           mlo=False, links=[{"link_id": 0, "rssi_dbm": -61,
                                                              "center_frequency_raw": 5180,
                                                              "bandwidth_raw": 80}])
    return fake


# ------------------------------------------------------------------ wireless
def test_wireless_connected_values_come_straight_from_the_api():
    w = native.wireless(WIFI, backend=connected_wifi())
    assert (w["state"], w["ssid"], w["bssid"], w["quality"], w["rssi_dbm"], w["channel"]) == \
        ("connected", "ExampleNet", "02:11:22:33:44:55", 72, -61, 36)
    assert (w["rx_mbps"], w["tx_mbps"], w["phy_type"], w["auth"], w["cipher"]) == \
        (1201.0, 864.7, "802.11ax", "wpa3_sae", "ccmp")
    assert w["link_quality"] == 70 and w["links"][0]["rssi_dbm"] == -61
    assert "error" not in w
    json.dumps(w)


def test_wireless_rssi_is_never_derived_from_quality():
    fake = connected_wifi()
    fake.wlan_rssi_v[WIFI_GUID] = NativeError("WlanQueryInterface", t.ERROR_NOT_SUPPORTED)
    fake.wlan_rt[WIFI_GUID] = NativeError("WlanQueryInterface", t.ERROR_INVALID_PARAMETER)
    fake.wlan_chan[WIFI_GUID] = NativeError("WlanQueryInterface", t.ERROR_NOT_SUPPORTED)
    w = native.wireless(WIFI, backend=fake)
    assert "rssi_dbm" not in w and "channel" not in w and "link_quality" not in w
    assert w["quality"] == 72
    assert w["unavailable"] == {"rssi_dbm": 50, "channel": 50, "realtime": 87}


def test_wireless_location_denied_reports_permission_and_keeps_direct_values():
    fake = connected_wifi()
    fake.wlan_conn[WIFI_GUID] = NativeError("WlanQueryInterface(7)", t.ERROR_ACCESS_DENIED)
    w = native.wireless(WIFI, backend=fake)
    assert w["error"] == "permission_denied" and w["permission"] == "location"
    assert "ssid" not in w and "bssid" not in w and "quality" not in w
    assert w["rssi_dbm"] == -61 and w["channel"] == 36


def test_wireless_consent_deny_skips_the_gated_call():
    fake = connected_wifi()
    calls = []
    fake.location_consent = lambda: "deny"
    original = fake.wlan_connection
    fake.wlan_connection = lambda guid: calls.append(guid) or original(guid)
    w = native.wireless(WIFI, backend=fake)
    assert w["error"] == "permission_denied" and w["location_consent"] == "deny"
    assert calls == []


@pytest.mark.parametrize("ifaces, expected", [
    (NativeError("WlanOpenHandle", t.ERROR_SERVICE_NOT_ACTIVE), "wlan_service_unavailable"),
    (NativeError("WlanEnumInterfaces", t.ERROR_ACCESS_DENIED), "permission_denied"),
    ([], "not_a_wlan_interface"),
])
def test_wireless_errors_are_explicit(ifaces, expected):
    fake = FakeBackend()
    fake.wlan_ifaces = ifaces
    assert native.wireless(WIFI, backend=fake)["error"] == expected


def test_wireless_disconnected_is_a_state_not_an_error():
    fake = FakeBackend()
    fake.wlan_ifaces = [WlanInterface(WIFI_GUID, "x", 4)]
    w = native.wireless(WIFI, backend=fake)
    assert w["state"] == "disconnected" and "error" not in w and "ssid" not in w


def test_wireless_disconnect_race_and_non_utf8_ssid():
    fake = connected_wifi()
    fake.wlan_conn[WIFI_GUID] = NativeError("WlanQueryInterface(7)", t.ERROR_INVALID_STATE)
    assert native.wireless(WIFI, backend=fake)["state"] == "disconnected"
    w = native.wireless(WIFI, backend=connected_wifi(ssid=b"\xff\xfeAB"))
    assert w["ssid"] == "fffe4142" and w["ssid_hex"] is True


def test_wireless_rejects_non_wifi_adapter():
    assert native.wireless(ETH, backend=FakeBackend()) == {"error": "not_wifi"}


# ------------------------------------------------------------------ counters
STATS = {"InOctets": 1000, "OutOctets": 2000, "InUcastPkts": 10, "InNUcastPkts": 2,
         "OutUcastPkts": 20, "OutNUcastPkts": 1, "InErrors": 3, "OutErrors": 4,
         "InDiscards": 5, "OutDiscards": 6, "InUnknownProtos": 0, "OutQLen": 0}


def test_counters_map_mib_if_row2_and_duplex():
    fake = FakeBackend()
    fake.entries[12] = if_row(12, ETH_GUID, stats=STATS)
    fake.link[ETH_GUID] = {"media_connect": "connected", "duplex": "full", "xmit_bps": 1,
                           "rcv_bps": 1}
    c = native.counters(ETH, backend=fake)
    assert {k: c[k] for k in ("rx_bytes", "tx_bytes", "rx_packets", "tx_packets", "rx_errors",
                              "tx_errors", "rx_discards", "tx_discards")} == {
        "rx_bytes": 1000, "tx_bytes": 2000, "rx_packets": 12, "tx_packets": 21, "rx_errors": 3,
        "tx_errors": 4, "rx_discards": 5, "tx_discards": 6}
    assert c["speed_mbps"] == 1000.0 and c["duplex"] == "full" and "error" not in c
    json.dumps(c)


def test_counters_duplex_omitted_when_not_offered():
    fake = FakeBackend()
    fake.entries[12] = if_row(12, ETH_GUID, stats=STATS)
    c = native.counters(ETH, backend=fake)
    assert "duplex" not in c and c["duplex_unavailable"] == t.ERROR_INVALID_PARAMETER


def test_counters_detect_index_reuse_and_failures():
    fake = FakeBackend()
    fake.entries[12] = if_row(12, "{11111111-2222-3333-4444-5555555555AA}", stats=STATS)
    assert native.counters(ETH, backend=fake)["error"] == "identity_changed"
    assert native.counters(Adapter("Ethernet", index=99, guid=ETH_GUID),
                           backend=fake)["error"] == "interface_not_found"
    fake.errors["if_entry"] = NativeError("GetIfEntry2Ex", t.ERROR_ACCESS_DENIED)
    assert native.counters(ETH, backend=fake)["error"] == "permission_denied"


# -------------------------------------------------------------------- events
def ev(provider, event_id, when, data="", channel="System", record=1, positional=False):
    body = "".join(f"<Data>{escape(v)}</Data>" if positional else
                   f"<Data Name='{k}'>{escape(v)}</Data>"
                   for k, v in data) if data else ""
    return ("<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System>"
            f"<Provider Name='{provider}'/><EventID>{event_id}</EventID><Level>4</Level>"
            f"<TimeCreated SystemTime='{when}'/><EventRecordID>{record}</EventRecordID>"
            f"<Channel>{channel}</Channel><Computer>EXAMPLE-HOST</Computer></System>"
            f"<EventData>{body}</EventData></Event>")


T0 = "2026-12-21T10:00:00.1234567Z"
T0_MS = eventlog.parse_time_ms(T0)
NOW = T0_MS + 60_000
WLAN_OP = "Microsoft-Windows-WLAN-AutoConfig/Operational"
WLAN = "Microsoft-Windows-WLAN-AutoConfig"


def wlan_event(event_id, when, conn="0x5", extra=(), record=1):
    base = [("InterfaceGuid" if event_id < 11000 else "DeviceGuid", WIFI_GUID.lower()),
            ("InterfaceDescription", "Example Wireless Adapter"), ("ProfileName", "SecretProfile"),
            ("SSID", "SecretNet"), ("LocalMac", "02:AA:BB:CC:DD:EE"), ("ConnectionId", conn),
            ("Identity", "user@example.org"), ("User", "someone"), *extra]
    return ev(WLAN, event_id, when, base, WLAN_OP, record)


def test_events_keep_only_allow_listed_fields():
    fake = FakeBackend()
    fake.event_xml[WLAN_OP] = [
        wlan_event(8001, "2026-12-21T10:00:01Z", extra=[("PHYType", "802.11ax"),
                                                         ("AuthenticationAlgorithm", "WPA3-Personal"),
                                                         ("CipherAlgorithm", "AES-CCMP")]),
        wlan_event(8003, "2026-12-21T10:00:05Z", extra=[("ReasonCode", "0x2"),
                                                         ("Reason", "Secret text")], record=2)]
    out = native.events(T0_MS, backend=fake)
    text = json.dumps(out)
    for secret in ("SecretNet", "SecretProfile", "02:AA:BB", "user@example.org", "someone",
                   "EXAMPLE-HOST", "Secret text", "Example Wireless Adapter"):
        assert secret not in text
    connected, disconnected = out
    assert connected["category"] == "wlan_connected"
    assert connected["data"] == {"interface_guid": WIFI_GUID, "connection_id": 5,
                                 "phy_type": "802.11ax", "auth": "WPA3-Personal",
                                 "cipher": "AES-CCMP"}
    assert disconnected["category"] == "wlan_disconnected"
    assert disconnected["data"]["reason_code"] == 2
    assert set(connected) == {"timestamp_ms", "provider", "event_id", "category", "channel",
                              "record_id", "level", "data"}


def test_events_roam_is_reassociation_on_a_live_connection():
    fake = FakeBackend()
    fake.event_xml[WLAN_OP] = [
        wlan_event(8001, "2026-12-21T10:00:01Z", conn="0x9", record=1),
        wlan_event(11000, "2026-12-21T10:00:30Z", conn="0x9", record=2),
        wlan_event(11001, "2026-12-21T10:00:30.5Z", conn="0x9", record=3),
        wlan_event(8003, "2026-12-21T10:00:40Z", conn="0x9", record=4),
        wlan_event(11001, "2026-12-21T10:00:50Z", conn="0xA", record=5),
    ]
    cats = [e["category"] for e in native.events(T0_MS, backend=fake)]
    assert cats == ["wlan_connected", "wlan_association_started", "wlan_roam",
                    "wlan_disconnected", "wlan_associated"]


def test_events_power_clock_driver_dhcp_conflict_and_order():
    fake = FakeBackend()
    fake.event_xml["System"] = [
        ev("Microsoft-Windows-Kernel-General", 1, "2026-12-21T10:00:20Z",
           [("NewTime", "2026-12-21T10:00:20.0000000Z"), ("OldTime", "2026-12-21T10:00:18.5Z"),
            ("TimeDeltaInMs", "1500"), ("Reason", "1"), ("ProcessName", r"C:\Secret\tool.exe")],
           record=30),
        ev("Microsoft-Windows-Kernel-Power", 42, "2026-12-21T10:00:02Z",
           [("TargetState", "4"), ("EffectiveState", "4"), ("Reason", "7")], record=10),
        ev("Microsoft-Windows-Kernel-Power", 107, "2026-12-21T10:00:12Z",
           [("TargetState", "4"), ("EffectiveState", "4"), ("WakeFromState", "4")], record=20),
        ev("Microsoft-Windows-NDIS", 10400, "2026-12-21T10:00:15Z",
           [("IfGuid", ETH_GUID), ("IfIndex", "12"), ("IfLuid", "123"),
            ("AdapterName", "Example NIC"), ("ResetReason", "3"), ("ResetCount", "2")], record=25),
        ev("Tcpip", 4199, "2026-12-21T10:00:16Z", [("x", ""), ("y", "192.0.2.10"),
                                                   ("z", "02-AA-BB-CC-DD-EE")],
           record=26, positional=True),
        ev("Microsoft-Windows-Some-Other", 1, "2026-12-21T10:00:17Z", record=27),
    ]
    fake.event_xml["Microsoft-Windows-Dhcp-Client/Admin"] = [
        ev("Microsoft-Windows-Dhcp-Client", 1003, "2026-12-21T10:00:19Z",
           [("HWLength", "6"), ("HWAddress", "02AABBCCDDEE"), ("StatusCode", "121")],
           "Microsoft-Windows-Dhcp-Client/Admin", record=3)]
    out = native.events(T0_MS, backend=fake)
    assert [e["category"] for e in out] == ["sleep", "resume", "driver_reset", "address_conflict",
                                            "dhcp_renew_failed", "clock"]
    by = {e["category"]: e["data"] for e in out}
    assert by["clock"] == {"new_ms": T0_MS - 123 + 20_000, "old_ms": T0_MS - 123 + 18_500,
                           "delta_ms": 1500, "reason": 1}
    assert by["driver_reset"] == {"interface_guid": ETH_GUID, "index": 12, "reset_reason": 3,
                                  "reset_count": 2}
    assert by["address_conflict"] == {"address": "192.0.2.10"}
    assert by["dhcp_renew_failed"] == {"family": 4, "status_code": 121}
    assert "Secret" not in json.dumps(out) and "02AABB" not in json.dumps(out)


def test_events_hotplug_and_dock_without_device_ids():
    ch = "Microsoft-Windows-Kernel-PnP/Configuration"
    fake = FakeBackend()
    fake.event_xml[ch] = [
        ev("Microsoft-Windows-Kernel-PnP", 410, "2026-12-21T10:00:01Z",
           [("DeviceInstanceId", r"USB\VID_0000&PID_0000\SERIAL123"),
            ("ClassGuid", "{4d36e972-e325-11ce-bfc1-08002be10318}"), ("Status", "0x0"),
            ("Problem", "0x0")], ch, 1),
        ev("Microsoft-Windows-Kernel-PnP", 420, "2026-12-21T10:00:02Z",
           [("DeviceInstanceId", r"HID\VID_0000\1"),
            ("ClassGuid", "{745a17a0-74d3-11d0-b6fe-00a0c90f57da}")], ch, 2),
        ev("Microsoft-Windows-Kernel-PnP", 420, "2026-12-21T10:00:03Z",
           [("DeviceInstanceId", r"ACPI\PNP0C15\1"),
            ("ClassGuid", "{4d36e97d-e325-11ce-bfc1-08002be10318}")], ch, 3),
    ]
    out = native.events(T0_MS, backend=fake)
    assert [(e["category"], e["data"].get("bus"), e["data"]["action"]) for e in out] == [
        ("hotplug", "USB", "started"), ("dock", "ACPI", "deleted")]
    assert "SERIAL123" not in json.dumps(out)


def test_events_unreadable_channels_are_reported_first():
    fake = FakeBackend()
    fake.event_xml["System"] = NativeError("EvtQuery", t.ERROR_ACCESS_DENIED)
    fake.event_xml["Microsoft-Windows-Wired-AutoConfig/Operational"] = \
        NativeError("EvtQuery", t.ERROR_EVT_CHANNEL_NOT_FOUND)
    fake.event_xml[WLAN_OP] = [wlan_event(8001, "2026-12-21T10:00:01Z")]
    out = native.events(T0_MS, backend=fake)
    errs = [(e["channel"], e["data"]["error"]) for e in out if e["category"] == "source_error"]
    assert errs == [("System", "permission_denied"),
                    ("Microsoft-Windows-Wired-AutoConfig/Operational", "channel_not_found")]
    assert out[-1]["category"] == "wlan_connected"


def test_events_truncation_is_visible_and_keeps_newest():
    fake = FakeBackend()
    fake.event_xml[WLAN_OP] = [wlan_event(8003, f"2026-12-21T10:00:{s:02d}Z", record=s)
                               for s in range(1, 21)]
    out = native.events(T0_MS, backend=fake, limit=5)
    assert len(out) == 5 and out[0]["data"]["error"] == "truncated"
    assert [e["record_id"] for e in out[1:]] == [17, 18, 19, 20]


def test_events_time_filter_and_lookback_cap():
    fake = FakeBackend()
    fake.event_xml[WLAN_OP] = [wlan_event(8003, "2026-12-21T09:59:59Z")]
    assert native.events(T0_MS, backend=fake) == []
    fake.calls.clear()
    eventlog.events(0, fake, now_ms=NOW)
    queries = [c[1] for c in fake.calls if c[0] == "query_events"]
    assert all(eventlog.iso_utc(NOW - eventlog.MAX_LOOKBACK_MS) in q for q in queries)


def test_event_queries_are_well_formed_xml():
    for channel in eventlog.CHANNELS:
        for by_provider in (True, False):
            q = eventlog.build_query(channel, T0_MS, by_provider)
            root = ET.fromstring(q)
            selects = root.findall("./Query/Select")
            assert selects and all(s.get("Path") == channel for s in selects)
            assert all(">=" in s.text for s in selects)
    assert eventlog.ids_for(WLAN_OP, WLAN)[0] == 8000
    assert 8001 not in eventlog.ids_for("System", WLAN)


def test_parse_time_handles_seven_and_nine_digit_fractions():
    assert eventlog.parse_time_ms("2026-12-21T10:00:00.1234567Z") == \
        eventlog.parse_time_ms("2026-12-21T10:00:00.123999999Z")
    assert eventlog.parse_time_ms("\u200e2026\u200e-12-21T10:00:00Z") is not None
    assert eventlog.parse_time_ms("garbage") is None


# -------------------------------------------------------------- change monitor
def test_change_monitor_wakes_on_notification_and_cancels():
    fake = FakeBackend()
    mon = native.ChangeMonitor(backend=fake).start()
    assert fake.registered is not None and mon.wait(0) is False
    fake.registered("interface", 0, 0)
    fake.registered("address", 1, 0)
    assert mon.wait(0) is True and mon.generation == 2
    assert dict(mon.kinds) == {"interface": 1, "address": 1}
    mon.close()
    assert fake.registered is None and not mon.running
