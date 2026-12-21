"""app.native: discovery, route and ICMP logic against a scripted backend.

Offline and deterministic: no Windows calls, no packets, no sleeps.
"""
from __future__ import annotations

import json

import pytest

from app import native
from app.model import Adapter, OUTCOMES, STATES
from app.native import _ctypes as t
from app.native import echo, routing
from app.native._records import NativeError, NativeUnavailable
from tests.test_native_support import (BT_GUID, DIRECT_GUID, ETH_GUID, HW, HYPERV_GUID,
                                       VBOX_GUID, WIFI_GUID, FakeBackend, echo_ok, echo_status,
                                       ethernet_world, gaa, if_row, ipif, route_row, uni)
from app.native._records import WlanConnection, WlanInterface


@pytest.fixture(autouse=True)
def _fresh_cache():
    routing.clear_cache()
    yield
    routing.clear_cache()


def eth_adapter(fake=None, **kw):
    fake = fake or ethernet_world(FakeBackend(), **kw)
    return native.discover(backend=fake)[0], fake


# ------------------------------------------------------------------ discovery
def test_only_physical_hardware_adapters_are_reported():
    fake = FakeBackend()
    fake.rows = [
        if_row(12, ETH_GUID),
        if_row(11, VBOX_GUID, description="Example Host-Only Ethernet Adapter",
               flags=t.IF_FLAG_ENDPOINT),                       # VirtualBox-like
        if_row(21, HYPERV_GUID, description="Example Virtual Ethernet Adapter",
               medium=t.NDIS_PHYSICAL_MEDIUM_UNSPECIFIED, flags=0),  # Hyper-V / WSL
        if_row(13, BT_GUID, description="Bluetooth Device (Personal Area Network)",
               medium=t.NDIS_PHYSICAL_MEDIUM_BLUETOOTH, flags=0),
        if_row(30, DIRECT_GUID, description="Example Wi-Fi Direct Virtual Adapter",
               if_type=t.IF_TYPE_IEEE80211, medium=t.NDIS_PHYSICAL_MEDIUM_NATIVE_802_11,
               flags=t.IF_FLAG_CONNECTOR_PRESENT),
        if_row(40, "{11111111-2222-3333-4444-555555555540}", flags=HW | t.IF_FLAG_FILTER,
               description="Example PCIe GbE Controller-Example Filter-0000"),
        if_row(41, "{11111111-2222-3333-4444-555555555541}", flags=t.IF_FLAG_HARDWARE,
               description="Hardware flag but no connector"),
        if_row(42, "{11111111-2222-3333-4444-555555555542}", flags=HW,
               description="Example Virtual Miniport claiming hardware"),
    ]
    fake.addresses = [gaa(12, ETH_GUID, [uni("192.0.2.10")], ["192.0.2.1"]),
                      gaa(11, VBOX_GUID, [uni("198.51.100.1")]),
                      gaa(21, HYPERV_GUID, [uni("198.51.100.65", 28)])]
    adapters = native.discover(backend=fake)
    assert [(a.path, a.index, a.guid) for a in adapters] == [("Ethernet", 12, ETH_GUID)]


def test_wifi_classified_by_medium_and_reported_with_ssid():
    fake = FakeBackend()
    fake.rows = [if_row(7, WIFI_GUID, alias="Wi-Fi", description="Example Wireless Adapter",
                        if_type=t.IF_TYPE_IEEE80211,
                        medium=t.NDIS_PHYSICAL_MEDIUM_NATIVE_802_11, speed=866_700_000)]
    fake.addresses = [gaa(7, WIFI_GUID, [uni("198.51.100.20")], ["198.51.100.1"], name="Wi-Fi",
                          if_type=t.IF_TYPE_IEEE80211)]
    fake.wlan_ifaces = [WlanInterface(WIFI_GUID, "Example Wireless Adapter", 1)]
    fake.wlan_conn[WIFI_GUID] = WlanConnection(
        state=1, mode=0, profile="ExampleProfile", ssid=b"ExampleNet", bss_type=1,
        bssid="02:11:22:33:44:55", phy_type=8, signal_quality=80, rx_rate=866700,
        tx_rate=780000, security_enabled=True, onex_enabled=False, auth_algorithm=7,
        cipher_algorithm=4)
    (a,) = native.discover(backend=fake)
    assert a.path == "Wi-Fi" and a.up and a.state == "PARTIALLY_VERIFIED"
    assert a.details["ssid"] == "ExampleNet" and a.details["bssid"] == "02:11:22:33:44:55"
    assert a.details["profile"] == "ExampleProfile"
    assert a.identity[7] == "ExampleNet"


def test_wifi_location_denied_is_obvious_and_not_partially_verified():
    fake = FakeBackend()
    fake.rows = [if_row(7, WIFI_GUID, if_type=t.IF_TYPE_IEEE80211,
                        medium=t.NDIS_PHYSICAL_MEDIUM_NATIVE_802_11)]
    fake.addresses = [gaa(7, WIFI_GUID, [uni("198.51.100.20")], ["198.51.100.1"])]
    fake.wlan_ifaces = [WlanInterface(WIFI_GUID, "x", 1)]
    fake.wlan_conn[WIFI_GUID] = NativeError("WlanQueryInterface(7)", t.ERROR_ACCESS_DENIED)
    (a,) = native.discover(backend=fake)
    assert a.state == "INSUFFICIENT_PERMISSIONS"
    assert a.details["wlan_error"] == "permission_denied"
    assert "ssid" not in a.details and "bssid" not in a.details


@pytest.mark.parametrize("row_kw, unicast, gateways, expected, up", [
    ({"admin": 2, "oper": t.IF_OPER_NOT_PRESENT, "media": 0}, [], [], "ADAPTER_DISABLED", False),
    ({"oper": 2, "media": t.MEDIA_DISCONNECTED, "speed": 0}, [], [], "DISCONNECTED", False),
    ({}, [], [], "NO_ADDRESS", True),
    ({}, [uni("169.254.10.20", 16)], [], "SELF_ASSIGNED_ADDRESS", True),
    ({}, [uni("192.0.2.10")], [], "NO_GATEWAY", True),
    ({}, [uni("192.0.2.10", dad=t.DAD_TENTATIVE)], ["192.0.2.1"], "NO_ADDRESS", True),
    ({}, [uni("192.0.2.10", dad=t.DAD_DUPLICATE)], ["192.0.2.1"], "NO_ADDRESS", True),
    ({}, [uni("192.0.2.10")], ["192.0.2.1"], "PARTIALLY_VERIFIED", True),
    ({"flags": HW | t.IF_FLAG_NOT_AUTHENTICATED}, [uni("192.0.2.10")], ["192.0.2.1"],
     "UNVERIFIED", True),
])
def test_states_from_discovery(row_kw, unicast, gateways, expected, up):
    fake = FakeBackend()
    fake.rows = [if_row(12, ETH_GUID, **row_kw)]
    fake.addresses = [gaa(12, ETH_GUID, unicast, gateways)]
    (a,) = native.discover(backend=fake)
    assert a.state == expected and a.state in STATES
    assert a.up is up
    assert a.state != "VERIFIED"


def test_disabled_adapter_still_visible_without_ip_binding():
    fake = FakeBackend()
    fake.rows = [if_row(12, ETH_GUID, admin=2, oper=t.IF_OPER_NOT_PRESENT, media=0, speed=0)]
    (a,) = native.discover(backend=fake)          # not in GetAdaptersAddresses at all
    assert a.state == "ADAPTER_DISABLED" and not a.up and a.address == ""
    assert a.details["ip_bound"] is False and a.speed_mbps is None


def test_duplicate_address_from_dad_marks_adapter_unverified():
    fake = FakeBackend()
    fake.rows = [if_row(12, ETH_GUID)]
    fake.addresses = [gaa(12, ETH_GUID, [uni("192.0.2.10"), uni("192.0.2.11", dad=t.DAD_DUPLICATE)],
                          ["192.0.2.1"])]
    (a,) = native.discover(backend=fake)
    assert a.address == "192.0.2.10"
    assert a.details["address_conflict"] == ["192.0.2.11"]
    assert a.state == "UNVERIFIED"


def test_duplicate_networks_keep_each_adapters_own_address_and_gateway():
    fake = FakeBackend()
    fake.rows = [if_row(12, ETH_GUID),
                 if_row(7, WIFI_GUID, if_type=t.IF_TYPE_IEEE80211,
                        medium=t.NDIS_PHYSICAL_MEDIUM_NATIVE_802_11)]
    fake.addresses = [gaa(12, ETH_GUID, [uni("192.0.2.10")], ["192.0.2.1"]),
                      gaa(7, WIFI_GUID, [uni("192.0.2.77")], ["192.0.2.1"], metric=35)]
    fake.wlan_ifaces = [WlanInterface(WIFI_GUID, "x", 1)]
    fake.wlan_conn[WIFI_GUID] = WlanConnection(1, 0, "p", b"ExampleNet", 1, "02:00:00:00:00:09",
                                               8, 70, 1000, 1000, True, False, 7, 4)
    eth, wifi = native.discover(backend=fake)
    assert (eth.path, eth.address, eth.gateway) == ("Ethernet", "192.0.2.10", "192.0.2.1")
    assert (wifi.path, wifi.address, wifi.gateway) == ("Wi-Fi", "192.0.2.77", "192.0.2.1")
    assert eth.details["shared_subnet_with"] == [7] and wifi.details["shared_subnet_with"] == [12]
    assert eth.state == wifi.state == "PARTIALLY_VERIFIED"


def test_same_address_on_two_adapters_is_a_conflict():
    fake = FakeBackend()
    fake.rows = [if_row(12, ETH_GUID), if_row(13, "{11111111-2222-3333-4444-555555555599}",
                                              mac="02:00:00:00:00:02")]
    fake.addresses = [gaa(12, ETH_GUID, [uni("192.0.2.10")], ["192.0.2.1"]),
                      gaa(13, "{11111111-2222-3333-4444-555555555599}", [uni("192.0.2.10")],
                          ["192.0.2.1"])]
    adapters = native.discover(backend=fake)
    assert all(a.details["address_conflict"] == ["192.0.2.10"] for a in adapters)
    assert all(a.state == "UNVERIFIED" for a in adapters)


def test_ipv6_lists_preferred_sources_only_and_placeholder_dns_dropped():
    fake = FakeBackend()
    fake.rows = [if_row(12, ETH_GUID)]
    fake.addresses = [gaa(12, ETH_GUID, [
        uni("2001:db8:1::10", 64, suffix=4, prefix_origin=4),
        uni("2001:db8:1::99", 128, suffix=t.SUFFIX_RANDOM, prefix_origin=4),
        uni("2001:db8:2::10", 64, dad=t.DAD_DEPRECATED, suffix=4, prefix_origin=4),
        uni("fe80::10", 64, suffix=4, prefix_origin=2),
        uni("192.0.2.10")], ["fe80::1", "192.0.2.1"],
        ["2001:db8::53", "2001:db8::53", "192.0.2.53", "fec0:0:0:ffff::1"])]
    (a,) = native.discover(backend=fake)
    assert a.details["ipv6"] == ["2001:db8:1::10", "2001:db8:1::99"]
    assert a.details["ipv6_temporary"] == ["2001:db8:1::99"]
    assert a.details["ipv6_deprecated"] == ["2001:db8:2::10"]
    assert a.details["ipv6_link_local"] == ["fe80::10"]
    assert a.details["gateway6"] == "fe80::1" and a.gateway == "192.0.2.1"
    assert a.dns == ("2001:db8::53", "192.0.2.53")


def test_ipv6_only_adapter_uses_ipv6_primary():
    fake = FakeBackend()
    fake.rows = [if_row(12, ETH_GUID)]
    fake.addresses = [gaa(12, ETH_GUID, [uni("2001:db8:1::10", 64)], ["fe80::1"])]
    (a,) = native.discover(backend=fake)
    assert (a.address, a.prefix, a.gateway, a.state) == ("2001:db8:1::10", 64, "fe80::1",
                                                         "PARTIALLY_VERIFIED")


def test_vpn_default_route_on_virtual_interface_sets_vpn_active():
    fake = ethernet_world(FakeBackend())
    fake.rows.append(if_row(50, "{11111111-2222-3333-4444-555555555550}",
                            description="Example WireGuard Tunnel", if_type=t.IF_TYPE_PROP_VIRTUAL,
                            medium=0, flags=0))
    fake.routes += [route_row(50, "0.0.0.0/1", ""), route_row(50, "128.0.0.0/1", "")]
    (a,) = native.discover(backend=fake)
    assert a.details["vpn_active"] is True and a.details["vpn_routes"][0]["index"] == 50


def test_virtual_switch_default_route_is_not_called_vpn():
    fake = ethernet_world(FakeBackend())
    fake.rows.append(if_row(21, HYPERV_GUID, description="Example Virtual Ethernet Adapter",
                            medium=0, flags=0))
    fake.routes.append(route_row(21, "0.0.0.0/0", "198.51.100.1"))
    (a,) = native.discover(backend=fake)
    assert a.details["vpn_active"] is False and a.details["virtual_default_route"] is True


def test_discover_raises_on_enumeration_failure_instead_of_returning_empty():
    fake = FakeBackend()
    fake.errors["adapter_addresses"] = NativeError("GetAdaptersAddresses", t.ERROR_ACCESS_DENIED)
    with pytest.raises(NativeError) as info:
        native.discover(backend=fake)
    assert info.value.permission


def test_discover_details_are_json_safe_and_ordered():
    fake = ethernet_world(FakeBackend())
    fake.rows.append(if_row(30, "{11111111-2222-3333-4444-555555555530}", oper=2,
                            media=t.MEDIA_DISCONNECTED, mac="02:00:00:00:00:30"))
    adapters = native.discover(backend=fake)
    assert [a.index for a in adapters] == [12, 30]       # connected first
    json.dumps([a.to_dict() for a in adapters])


def test_unsupported_backend_import_safe_and_fails_closed():
    from app.native._backend import UnsupportedBackend
    b = UnsupportedBackend()
    with pytest.raises(NativeUnavailable):
        native.discover(backend=b)
    a = Adapter("Ethernet", index=3, guid=ETH_GUID, address="192.0.2.10")
    assert native.route(a, "192.0.2.1", "192.0.2.10", backend=b)["reason"] == "native_unavailable"
    r = native.icmp(a, "192.0.2.1", backend=b)
    assert r.outcome in OUTCOMES and r.outcome != "SUCCESS" and r.verification == "UNVERIFIED"
    assert native.counters(a, backend=b)["error"] == "native_unavailable"
    assert native.events(0, backend=b)[0]["data"]["error"] == "native_unavailable"


# ---------------------------------------------------------------------- route
def test_route_ok_via_gateway_and_on_link():
    a, fake = eth_adapter()
    r = native.route(a, "203.0.113.5", "192.0.2.10", backend=fake)
    assert r["ok"] and r["reason"] == "ok"
    assert (r["index"], r["source"], r["next_hop"], r["on_link"]) == (12, "192.0.2.10",
                                                                     "192.0.2.1", False)
    r = native.route(a, "192.0.2.1", "192.0.2.10", backend=fake)
    assert r["ok"] and r["next_hop"] == "" and r["on_link"] is True
    assert ("best_route", 12, "192.0.2.10", "192.0.2.1") in fake.calls


def test_route_rejects_answer_for_another_interface():
    # GetBestRoute2 treats the source as a preference: it may answer for another index
    a, fake = eth_adapter()
    fake.best[(12, "192.0.2.10", "203.0.113.5")] = (0, route_row(7, "0.0.0.0/0", "192.0.2.1"),
                                                   "192.0.2.10")
    r = native.route(a, "203.0.113.5", "192.0.2.10", backend=fake)
    assert not r["ok"] and r["reason"] == "interface_mismatch" and r["index"] == 7


def test_route_rejects_different_best_source():
    a, fake = eth_adapter()
    fake.best[(12, "192.0.2.10", "203.0.113.5")] = (0, route_row(12), "192.0.2.99")
    r = native.route(a, "203.0.113.5", "192.0.2.10", backend=fake)
    assert not r["ok"] and r["reason"] == "source_mismatch" and r["source"] == "192.0.2.99"


def test_route_source_must_be_on_the_interface_now():
    a, fake = eth_adapter()
    r = native.route(a, "203.0.113.5", "198.51.100.20", backend=fake)
    assert not r["ok"] and r["reason"] == "source_not_on_interface"
    assert not any(c[0] == "best_route" for c in fake.calls)


@pytest.mark.parametrize("dad, reason, ok", [(t.DAD_DUPLICATE, "source_conflict", False),
                                             (t.DAD_TENTATIVE, "source_not_ready", False),
                                             (t.DAD_DEPRECATED, "ok", True)])
def test_route_source_dad_state(dad, reason, ok):
    a, fake = eth_adapter()
    fake.unicast[(12, "192.0.2.10")] = uni("192.0.2.10", dad=dad)
    r = native.route(a, "203.0.113.5", "192.0.2.10", backend=fake)
    assert r["ok"] is ok and r["reason"] == reason


def test_route_no_route_has_no_fallback():
    a, fake = eth_adapter()
    fake.best_default = lambda *_: (t.ERROR_NETWORK_UNREACHABLE, None, "")
    r = native.route(a, "203.0.113.5", "192.0.2.10", backend=fake)
    assert not r["ok"] and r["reason"] == "no_route" and r["code"] == t.ERROR_NETWORK_UNREACHABLE
    assert [c for c in fake.calls if c[0] == "best_route"] == [
        ("best_route", 12, "192.0.2.10", "203.0.113.5")]


def test_route_interface_disconnected_or_missing():
    a, fake = eth_adapter()
    fake.ipifs = [ipif(12, 4, connected=False)]
    assert native.route(a, "203.0.113.5", "192.0.2.10", backend=fake)["reason"] == \
        "interface_disconnected"
    fake.ipifs = []
    assert native.route(a, "203.0.113.5", "192.0.2.10", backend=fake)["reason"] == \
        "interface_not_found"


def test_route_weak_host_send_anywhere_fails_closed():
    a, fake = eth_adapter()
    fake.ipifs.append(ipif(7, 4, weak=True))
    r = native.route(a, "203.0.113.5", "192.0.2.10", backend=fake)
    assert not r["ok"] and r["reason"] == "weak_host_send"
    assert r["weak_host_send_interfaces"] == [7]


def test_route_loopback_answer_rejected():
    a, fake = eth_adapter()
    fake.best[(12, "192.0.2.10", "192.0.2.10")] = (0, route_row(12, "192.0.2.10/32", "",
                                                                loopback=True), "192.0.2.10")
    assert native.route(a, "192.0.2.10", "192.0.2.10", backend=fake)["reason"] == "loopback_route"


@pytest.mark.parametrize("dst, src, reason", [
    ("2001:db8::1", "192.0.2.10", "family_mismatch"),
    ("not-an-ip", "192.0.2.10", "invalid_destination"),
    ("224.0.0.1", "192.0.2.10", "invalid_destination"),
    ("255.255.255.255", "192.0.2.10", "invalid_destination"),
    ("127.0.0.1", "192.0.2.10", "loopback_destination"),
    ("203.0.113.5", "0.0.0.0", "invalid_source"),
    ("203.0.113.5", "169.254.1.2", "self_assigned_source"),
    ("2001:db8::1", "fe80::10", "source_scope"),
    ("fe80::1%99", "fe80::10", "scope_mismatch"),
])
def test_route_input_validation(dst, src, reason):
    a, fake = eth_adapter()
    r = native.route(a, dst, src, backend=fake)
    assert not r["ok"] and r["reason"] == reason
    assert not any(c[0] == "best_route" for c in fake.calls)


def test_route_permission_and_api_errors_are_explicit():
    a, fake = eth_adapter()
    fake.errors["unicast_entry"] = NativeError("GetUnicastIpAddressEntry", t.ERROR_ACCESS_DENIED)
    r = native.route(a, "203.0.113.5", "192.0.2.10", backend=fake)
    assert r["reason"] == "permission_denied" and r["code"] == 5 and not r["ok"]
    fake.errors["unicast_entry"] = RuntimeError("bug")
    r = native.route(a, "203.0.113.5", "192.0.2.10", backend=fake)
    assert r["reason"] == "internal_error" and not r["ok"]


def test_route_ipv6_link_local_scope_accepted():
    fake = FakeBackend()
    fake.rows = [if_row(12, ETH_GUID)]
    fake.addresses = [gaa(12, ETH_GUID, [uni("fe80::10", 64), uni("2001:db8::10", 64)],
                          ["fe80::1"])]
    fake.ipifs = [ipif(12, 6)]
    fake.unicast[(12, "fe80::10")] = uni("fe80::10", 64)
    fake.best[(12, "fe80::10", "fe80::1")] = (0, route_row(12, "fe80::/64", ""), "fe80::10")
    (a,) = native.discover(backend=fake)
    r = native.route(a, "fe80::1%12", "fe80::10", backend=fake)
    assert r["ok"] and r["destination"] == "fe80::1" and r["on_link"]


# ----------------------------------------------------------------------- icmp
def test_icmp_success_is_partially_verified_with_route_and_monotonic_latency(monkeypatch):
    a, fake = eth_adapter()
    ticks = iter([10.0, 10.0042])
    monkeypatch.setattr(echo, "clock", lambda: next(ticks))
    fake.echo = [echo_ok("192.0.2.1", rtt=4)]
    r = native.icmp(a, "192.0.2.1", backend=fake)
    assert r.outcome == "SUCCESS" and r.verification == "PARTIALLY_VERIFIED"
    assert r.latency_ms == pytest.approx(4.2)
    d = r.details
    assert d["route"]["ok"] and d["route_after"]["ok"] and d["source"] == "192.0.2.10"
    assert d["sent"] is True and d["rtt_reported_ms"] == 4 and d["timeout_ms"] == 800
    assert ("icmp_echo", "192.0.2.10", "192.0.2.1", 12, 800, 32) in fake.calls
    json.dumps(d)


def test_icmp_never_verified_for_any_outcome():
    for reply in (echo_ok("192.0.2.1"), echo_status(11010, count=0),
                  echo_status(11003, "192.0.2.10"), echo_ok("192.0.2.99")):
        a, fake = eth_adapter()
        fake.echo = [reply]
        assert native.icmp(a, "192.0.2.1", backend=fake).verification != "VERIFIED"


@pytest.mark.parametrize("reply, outcome", [
    (echo_status(11010, count=0), "TIMEOUT"),
    (echo_status(11003, "192.0.2.10"), "HOST_UNREACHABLE"),
    (echo_status(11002, "192.0.2.1"), "NETWORK_UNREACHABLE"),
    (echo_status(11013, "192.0.2.1"), "UNEXPECTED_RESPONSE"),
    (echo_status(t.ERROR_NETWORK_UNREACHABLE, count=0), "NETWORK_UNREACHABLE"),
    (echo_status(11050, count=0), "PROBE_ERROR"),
    (echo_status(0, count=0), "PROBE_ERROR"),
])
def test_icmp_status_mapping(reply, outcome):
    a, fake = eth_adapter()
    fake.echo = [reply]
    r = native.icmp(a, "203.0.113.5", backend=fake)
    assert r.outcome == outcome and r.outcome in OUTCOMES
    assert r.latency_ms is None
    expected = "PARTIALLY_VERIFIED" if outcome != "PROBE_ERROR" else "UNVERIFIED"
    assert r.verification == expected


def test_icmp_reply_from_other_host_is_unexpected():
    a, fake = eth_adapter()
    fake.echo = [echo_ok("192.0.2.99")]
    r = native.icmp(a, "192.0.2.1", backend=fake)
    assert r.outcome == "UNEXPECTED_RESPONSE" and r.details["reply_address"] == "192.0.2.99"


def test_icmp_late_success_is_late_response(monkeypatch):
    a, fake = eth_adapter()
    ticks = iter([1.0, 1.9])
    monkeypatch.setattr(echo, "clock", lambda: next(ticks))
    fake.echo = [echo_ok("192.0.2.1", rtt=900)]
    r = native.icmp(a, "192.0.2.1", timeout=0.8, backend=fake)
    assert r.outcome == "LATE_RESPONSE" and r.latency_ms == pytest.approx(900.0)


def test_icmp_sends_nothing_when_route_fails():
    a, fake = eth_adapter()
    fake.best_default = lambda *_: (t.ERROR_NOT_FOUND, None, "")
    r = native.icmp(a, "203.0.113.5", backend=fake)
    assert r.outcome == "NETWORK_UNREACHABLE" and r.verification == "UNVERIFIED"
    assert r.details["sent"] is False and r.details["route"]["reason"] == "no_route"
    assert not any(c[0] == "icmp_echo" for c in fake.calls)


def test_icmp_route_change_during_probe_is_probe_error():
    a, fake = eth_adapter()

    def reply(fb):
        fb.unicast.pop((12, "192.0.2.10"))       # address vanished mid-probe (DHCP change)
        return echo_status(11010, count=0)
    fake.echo = [reply]
    r = native.icmp(a, "203.0.113.5", backend=fake)
    assert r.outcome == "PROBE_ERROR" and r.verification == "UNVERIFIED"
    assert r.details["observed_outcome"] == "TIMEOUT"
    assert r.details["route_after"]["reason"] == "source_not_on_interface"


def test_icmp_disconnected_adapter_is_interface_unavailable():
    a, fake = eth_adapter()
    fake.ipifs = [ipif(12, 4, connected=False)]
    r = native.icmp(a, "192.0.2.1", backend=fake)
    assert r.outcome == "INTERFACE_UNAVAILABLE" and not r.details["sent"]


def test_icmp_self_assigned_only_adapter():
    fake = FakeBackend()
    fake.rows = [if_row(12, ETH_GUID)]
    fake.addresses = [gaa(12, ETH_GUID, [uni("169.254.10.20", 16)], [])]
    (a,) = native.discover(backend=fake)
    r = native.icmp(a, "203.0.113.5", backend=fake)
    assert r.outcome == "SELF_ASSIGNED_ADDRESS" and r.verification == "UNVERIFIED"


def test_icmp_permission_denied_from_api():
    a, fake = eth_adapter()
    fake.echo = [NativeError("IcmpSendEcho2Ex", t.ERROR_ACCESS_DENIED)]
    r = native.icmp(a, "192.0.2.1", backend=fake)
    assert r.outcome == "PERMISSION_DENIED" and r.details["code"] == 5


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), 61, "x"])
def test_icmp_invalid_timeout(timeout):
    a, fake = eth_adapter()
    r = native.icmp(a, "192.0.2.1", timeout=timeout, backend=fake)
    assert r.outcome == "PROBE_ERROR" and r.details["reason"] == "invalid_timeout"
    assert not any(c[0] == "icmp_echo" for c in fake.calls)


def test_icmp_ipv6_picks_stable_preferred_source_and_link_local_for_fe80():
    fake = FakeBackend()
    fake.rows = [if_row(12, ETH_GUID)]
    fake.addresses = [gaa(12, ETH_GUID, [
        uni("2001:db8:2::10", 64, dad=t.DAD_DEPRECATED, suffix=4),
        uni("2001:db8:1::99", 128, suffix=t.SUFFIX_RANDOM),
        uni("2001:db8:1::10", 64, suffix=4), uni("fe80::10", 64, suffix=4)], ["fe80::1"])]
    fake.ipifs = [ipif(12, 6)]
    for addr in ("2001:db8:1::10", "fe80::10"):
        fake.unicast[(12, addr)] = uni(addr, 64)
    fake.best_default = lambda i, s, d: (0, route_row(12, "::/0", "fe80::1"), s)
    (a,) = native.discover(backend=fake)
    fake.echo = [echo_ok("2001:db8::1"), echo_ok("fe80::1")]
    r = native.icmp(a, "2001:db8::1", backend=fake)
    assert r.details["source"] == "2001:db8:1::10" and r.outcome == "SUCCESS"
    r = native.icmp(a, "fe80::1", backend=fake)
    assert r.details["source"] == "fe80::10" and r.outcome == "SUCCESS"


def test_icmp_explicit_source_override_still_checked():
    a, fake = eth_adapter()
    r = native.icmp(a, "192.0.2.1", source="198.51.100.20", backend=fake)
    assert r.outcome == "INTERFACE_UNAVAILABLE"
    assert r.details["route"]["reason"] == "source_not_on_interface"
