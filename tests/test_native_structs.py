"""ctypes layouts and raw-buffer parsers of app.native.

Sizes and offsets were measured with MSVC 14.44 (x64) against Windows SDK
10.0.26100 headers; the layout tests run only on 64-bit Python. The live tests
at the end only read local state (no packets) and assert properties, not values.
"""
from __future__ import annotations

import ctypes
import json
import socket
import struct
import sys

import pytest

from app.model import PATHS, STATES, Adapter
from app.native import _ctypes as t
from app.native._backend import (inet_to_ip, ip_to_inet, parse_echo_reply, parse_link_state,
                                 parse_wlan_connection, parse_wlan_realtime)
from app.native._records import NativeError

X64 = ctypes.sizeof(ctypes.c_void_p) == 8
WINDOWS = sys.platform == "win32"

SIZES = {
    "SOCKADDR_INET": 28, "IP_ADDRESS_PREFIX": 32, "MIB_IPFORWARD_ROW2": 104,
    "MIB_IPFORWARD_TABLE2": 112, "MIB_IF_ROW2": 1352, "MIB_IF_TABLE2": 1360,
    "MIB_IPINTERFACE_ROW": 168, "MIB_IPINTERFACE_TABLE": 176, "MIB_UNICASTIPADDRESS_ROW": 80,
    "IP_ADAPTER_ADDRESSES_LH": 448, "IP_ADAPTER_UNICAST_ADDRESS_LH": 64,
    "IP_ADAPTER_SIMPLE_ADDRESS": 32, "SOCKET_ADDRESS": 16, "IP_OPTION_INFORMATION": 16,
    "WLAN_INTERFACE_INFO": 532, "WLAN_INTERFACE_INFO_LIST": 540,
    "WLAN_ASSOCIATION_ATTRIBUTES": 68, "WLAN_SECURITY_ATTRIBUTES": 16,
    "WLAN_CONNECTION_ATTRIBUTES": 604, "WLAN_RATE_SET": 256,
    "WLAN_REALTIME_CONNECTION_QUALITY_LINK_INFO": 272, "WLAN_REALTIME_CONNECTION_QUALITY": 296,
}
OFFSETS = [
    ("MIB_IF_ROW2", "InterfaceGuid", 12), ("MIB_IF_ROW2", "Alias", 28),
    ("MIB_IF_ROW2", "Description", 542), ("MIB_IF_ROW2", "PhysicalAddressLength", 1056),
    ("MIB_IF_ROW2", "Mtu", 1124), ("MIB_IF_ROW2", "Type", 1128),
    ("MIB_IF_ROW2", "PhysicalMediumType", 1140),
    ("MIB_IF_ROW2", "InterfaceAndOperStatusFlags", 1152), ("MIB_IF_ROW2", "OperStatus", 1156),
    ("MIB_IF_ROW2", "MediaConnectState", 1164), ("MIB_IF_ROW2", "NetworkGuid", 1168),
    ("MIB_IF_ROW2", "TransmitLinkSpeed", 1192), ("MIB_IF_ROW2", "InOctets", 1208),
    ("MIB_IF_ROW2", "OutQLen", 1344),
    ("MIB_IPFORWARD_ROW2", "DestinationPrefix", 12), ("MIB_IPFORWARD_ROW2", "NextHop", 44),
    ("MIB_IPFORWARD_ROW2", "Metric", 84), ("MIB_IPFORWARD_ROW2", "Loopback", 92),
    ("MIB_IPFORWARD_ROW2", "Origin", 100),
    ("MIB_IPINTERFACE_ROW", "InterfaceLuid", 8), ("MIB_IPINTERFACE_ROW", "InterfaceIndex", 16),
    ("MIB_IPINTERFACE_ROW", "ForwardingEnabled", 41), ("MIB_IPINTERFACE_ROW", "WeakHostSend", 42),
    ("MIB_IPINTERFACE_ROW", "ZoneIndices", 80), ("MIB_IPINTERFACE_ROW", "Metric", 148),
    ("MIB_IPINTERFACE_ROW", "Connected", 156),
    ("MIB_IPINTERFACE_ROW", "DisableDefaultRoutes", 166),
    ("MIB_UNICASTIPADDRESS_ROW", "InterfaceLuid", 32),
    ("MIB_UNICASTIPADDRESS_ROW", "InterfaceIndex", 40),
    ("MIB_UNICASTIPADDRESS_ROW", "DadState", 64),
    ("MIB_UNICASTIPADDRESS_ROW", "CreationTimeStamp", 72),
    ("IP_ADAPTER_ADDRESSES_LH", "Next", 8), ("IP_ADAPTER_ADDRESSES_LH", "FriendlyName", 72),
    ("IP_ADAPTER_ADDRESSES_LH", "Flags", 92), ("IP_ADAPTER_ADDRESSES_LH", "Ipv6IfIndex", 108),
    ("IP_ADAPTER_ADDRESSES_LH", "TransmitLinkSpeed", 184),
    ("IP_ADAPTER_ADDRESSES_LH", "FirstGatewayAddress", 208),
    ("IP_ADAPTER_ADDRESSES_LH", "Luid", 224), ("IP_ADAPTER_ADDRESSES_LH", "Dhcpv4Server", 232),
    ("IP_ADAPTER_ADDRESSES_LH", "Dhcpv6Server", 280),
    ("IP_ADAPTER_ADDRESSES_LH", "FirstDnsSuffix", 440),
    ("IP_ADAPTER_UNICAST_ADDRESS_LH", "Address", 16),
    ("IP_ADAPTER_UNICAST_ADDRESS_LH", "DadState", 40),
    ("IP_ADAPTER_UNICAST_ADDRESS_LH", "OnLinkPrefixLength", 56),
    ("WLAN_ASSOCIATION_ATTRIBUTES", "dot11Bssid", 40),
    ("WLAN_ASSOCIATION_ATTRIBUTES", "dot11PhyType", 48),
    ("WLAN_ASSOCIATION_ATTRIBUTES", "ulRxRate", 60),
    ("WLAN_CONNECTION_ATTRIBUTES", "wlanAssociationAttributes", 520),
    ("WLAN_CONNECTION_ATTRIBUTES", "wlanSecurityAttributes", 588),
    ("WLAN_REALTIME_CONNECTION_QUALITY_LINK_INFO", "lRssi", 12),
    ("WLAN_REALTIME_CONNECTION_QUALITY", "linksInfo", 24),
]


@pytest.mark.skipif(not X64, reason="layouts pinned for 64-bit Python")
@pytest.mark.parametrize("name, size", sorted(SIZES.items()))
def test_struct_size_matches_msvc(name, size):
    assert ctypes.sizeof(getattr(t, name)) == size


@pytest.mark.skipif(not X64, reason="layouts pinned for 64-bit Python")
@pytest.mark.parametrize("struct_name, field, offset", OFFSETS)
def test_struct_offset_matches_msvc(struct_name, field, offset):
    assert getattr(getattr(t, struct_name), field).offset == offset


def test_reply_buffer_constants():
    assert t.ICMPV6_ECHO_REPLY_SIZE == 36 and t.ICMPV6_STATUS_OFFSET == 28
    assert t.ICMP_ECHO_REPLY_SIZE == (40 if X64 else 28)
    assert t.IOCTL_NDIS_QUERY_GLOBAL_STATS == (0x17 << 16) | 2
    assert t.WLAN_OPCODE_RSSI == 0x10000102 and t.WLAN_OPCODE_REALTIME_CONNECTION_QUALITY == 19


def test_guid_round_trip_and_flag_bits():
    g = t.guid_from_str("{0A1B2C3D-4E5F-6071-8293-A4B5C6D7E8F9}")
    assert t.guid_str(g) == "{0A1B2C3D-4E5F-6071-8293-A4B5C6D7E8F9}"
    assert (t.IF_FLAG_HARDWARE, t.IF_FLAG_CONNECTOR_PRESENT, t.IF_FLAG_ENDPOINT) == (1, 4, 0x80)


def test_sockaddr_inet_round_trip():
    for addr, scope in (("192.0.2.7", 0), ("2001:db8::7", 0), ("fe80::7", 12)):
        sa = ip_to_inet(addr, scope)
        fam, text, sc = inet_to_ip(sa)
        assert (text, sc) == (addr, scope) and fam == (6 if ":" in addr else 4)


def test_wide_string_and_mac_helpers():
    arr = (ctypes.c_uint16 * 8)(*[ord(c) for c in "Wi-Fi"], 0, 0, 0)
    assert t.wstr(arr) == "Wi-Fi"
    assert t.mac_str((ctypes.c_uint8 * 8)(2, 0, 0, 0xAB, 0xCD, 0xEF, 9, 9), 6) == "02:00:00:ab:cd:ef"


PAYLOAD = b"VERA-NOC echo 0123456789abcdefgh"


def test_parse_ipv4_echo_reply_both_layouts():
    head = socket.inet_aton("192.0.2.1") + struct.pack("<IIHH", 0, 3, 32, 0)
    for tail in (b"\0" * 24, b"\0" * 12):            # ICMP_ECHO_REPLY (x64) / ICMP_ECHO_REPLY32
        r = parse_echo_reply(head + tail + PAYLOAD + b"\0" * 40, False, 1, 0, PAYLOAD)
        assert (r.address, r.status, r.rtt_ms, r.data_size, r.payload_echoed) == \
            ("192.0.2.1", 0, 3, 32, True)


def test_parse_ipv6_echo_reply():
    raw = (struct.pack("<HI", 0, 0) + socket.inet_pton(socket.AF_INET6, "2001:db8::1") +
           struct.pack("<I", 0) + b"\0\0" + struct.pack("<II", 11003, 7) + PAYLOAD)
    r = parse_echo_reply(raw, True, 1, 0, PAYLOAD)
    assert (r.address, r.status, r.rtt_ms, r.payload_echoed) == ("2001:db8::1", 11003, 7, True)


def test_parse_echo_reply_without_replies_keeps_last_error():
    r = parse_echo_reply(b"\0" * 64, False, 0, 11010, PAYLOAD)
    assert (r.count, r.last_error, r.address) == (0, 11010, "")


def test_parse_wlan_connection_and_realtime():
    c = t.WLAN_CONNECTION_ATTRIBUTES()
    c.isState, c.wlanConnectionMode = 1, 0
    name = "ExampleProfile"
    c.strProfileName[:len(name)] = [ord(ch) for ch in name]
    a = c.wlanAssociationAttributes
    a.dot11Ssid.uSSIDLength = 10
    a.dot11Ssid.ucSSID[:10] = list(b"ExampleNet")
    a.dot11Bssid[:] = [2, 0x11, 0x22, 0x33, 0x44, 0x55]
    a.dot11PhyType, a.wlanSignalQuality, a.ulRxRate, a.ulTxRate = 10, 77, 1201000, 960000
    s = c.wlanSecurityAttributes
    s.bSecurityEnabled, s.dot11AuthAlgorithm, s.dot11CipherAlgorithm = 1, 9, 4
    w = parse_wlan_connection(bytes(c))
    assert (w.profile, w.ssid, w.bssid, w.phy_type, w.signal_quality, w.rx_rate) == \
        ("ExampleProfile", b"ExampleNet", "02:11:22:33:44:55", 10, 77, 1201000)
    assert (w.auth_algorithm, w.cipher_algorithm, w.security_enabled) == (9, 4, True)

    q = t.WLAN_REALTIME_CONNECTION_QUALITY()
    q.dot11PhyType, q.ulLinkQuality, q.ulRxRate, q.ulTxRate, q.bIsMLOConnection = 11, 66, 5, 6, 1
    q.ulNumLinks = 2
    link = t.WLAN_REALTIME_CONNECTION_QUALITY_LINK_INFO
    l1, l2 = link(), link()
    l1.ucLinkID, l1.lRssi, l1.ulChannelCenterFrequencyMhz = 0, -58, 5180
    l2.ucLinkID, l2.lRssi, l2.ulChannelCenterFrequencyMhz = 1, -63, 6115
    raw = bytes(q)[:t.WLAN_REALTIME_CONNECTION_QUALITY.linksInfo.offset] + bytes(l1) + bytes(l2)
    rt = parse_wlan_realtime(raw)
    assert (rt.link_quality, rt.mlo) == (66, True)
    assert [(x["link_id"], x["rssi_dbm"], x["center_frequency_raw"]) for x in rt.links] == \
        [(0, -58, 5180), (1, -63, 6115)]


def test_parse_link_state():
    raw = struct.pack("<BBHii", 0x80, 1, 40, 1, 2) + b"\0" * 4 + struct.pack(
        "<QQiI", 1_000_000_000, 1_000_000_000, 3, 0xF)
    assert parse_link_state(raw) == {"media_connect": "connected", "duplex": "full",
                                     "xmit_bps": 1_000_000_000, "rcv_bps": 1_000_000_000}
    with pytest.raises(NativeError):
        parse_link_state(raw[:20])
    with pytest.raises(NativeError):
        parse_link_state(b"\x00" + raw[1:])


# ------------------------------------------------------- live, passive only
@pytest.mark.skipif(not WINDOWS, reason="Windows only")
def test_live_discover_is_physical_and_never_verified():
    from app import native
    adapters = native.discover()
    assert isinstance(adapters, list)
    for a in adapters:
        assert isinstance(a, Adapter) and a.path in PATHS and a.index > 0
        assert a.state in STATES and a.state != "VERIFIED"
        assert a.guid.startswith("{") and a.details["hardware"] is True
        json.dumps(a.to_dict())


@pytest.mark.skipif(not WINDOWS, reason="Windows only")
def test_live_route_lookup_is_constrained_and_sends_nothing():
    from app import native
    from app.native.routing import REASONS
    for a in native.discover():
        if a.address and ":" not in a.address:
            r = native.route(a, "192.0.2.123", a.address)       # TEST-NET-1: lookup only
            assert r["reason"] in REASONS and isinstance(r["ok"], bool)
            if r["ok"]:
                assert r["index"] == a.index and r["source"] == a.address


@pytest.mark.skipif(not WINDOWS, reason="Windows only")
def test_live_change_monitor_registers_and_cancels():
    from app import native
    with native.ChangeMonitor() as mon:
        assert mon.running
    assert not mon.running


def test_backend_refuses_off_windows_and_falls_back(monkeypatch):
    from app.native import _backend
    from app.native._records import NativeUnavailable
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(NativeUnavailable):
        _backend.WinBackend()
    previous = _backend.set_backend(None)
    try:
        assert isinstance(_backend.get_backend(), _backend.UnsupportedBackend)
    finally:
        _backend.set_backend(previous)
