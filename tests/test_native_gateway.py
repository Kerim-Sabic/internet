"""Gateway identity from the neighbor cache (offline, scripted backend).

Addresses are generic RFC 1918 / documentation values; MAC bytes are made up
(locally administered).
"""
from __future__ import annotations

import ctypes
import json
import sys

import pytest

from app import native
from app.native import _ctypes as t
from app.native import gateway
from app.native._records import NativeError, NativeUnavailable, NeighborEntry
from tests.test_native_support import ETH_GUID, FakeBackend, gaa, if_row, uni

GW = "10.20.30.1"
MAC = bytes([0x02, 0x10, 0x20, 0x30, 0x40, 0x50])
KEY = b"k" * 32


class GatewayFake(FakeBackend):
    def __init__(self, entry="default", key=KEY):
        super().__init__()
        self.rows = [if_row(12, ETH_GUID)]
        self.addresses = [gaa(12, ETH_GUID, [uni("10.20.30.40")], [GW])]
        self.entry = (NeighborEntry(12, GW, 5, t.NEIGHBOR_FLAG_ROUTER, MAC)
                      if entry == "default" else entry)
        self.key = key
        self.lookups = []

    def neighbor(self, index, address):
        self.lookups.append((index, address))
        if isinstance(self.entry, Exception):
            raise self.entry
        return self.entry

    def identity_key(self):
        if isinstance(self.key, Exception):
            raise self.key
        return self.key


def discover(fake):
    (a,) = native.discover(backend=fake)
    return a


def test_identity_is_keyed_hash_of_exact_entry_and_never_the_mac():
    fake = GatewayFake()
    a = discover(fake)
    ident = a.details["gateway_identity"]
    assert a.details["gateway_identity_status"] == "ok"
    assert a.details["gateway_neighbor_state"] == "reachable"
    assert ident == gateway.identity_hash(KEY, GW, MAC) and len(ident) == 64
    assert fake.lookups == [(12, GW)]                      # exact index + gateway only
    text = json.dumps(a.to_dict()).lower()
    for form in (MAC.hex(), "02:10:20:30:40:50", "02-10-20-30-40-50"):
        assert form not in text
    assert "physical" not in repr(fake.entry)


def test_identity_stable_and_sensitive_to_key_gateway_and_mac():
    first, second = discover(GatewayFake()), discover(GatewayFake())
    assert first.details["gateway_identity"] == second.details["gateway_identity"]
    base = gateway.identity_hash(KEY, GW, MAC)
    assert gateway.identity_hash(KEY, GW, MAC) == base
    assert gateway.identity_hash(b"x" * 32, GW, MAC) != base
    assert gateway.identity_hash(KEY, "10.20.30.2", MAC) != base
    assert gateway.identity_hash(KEY, GW, MAC[:5] + b"\x51") != base


@pytest.mark.parametrize("state, name", [(2, "probe"), (3, "delay"), (4, "stale"),
                                         (5, "reachable"), (6, "permanent")])
def test_resolved_states_accepted(state, name):
    a = discover(GatewayFake(NeighborEntry(12, GW, state, 0, MAC)))
    assert a.details["gateway_identity_status"] == "ok"
    assert a.details["gateway_neighbor_state"] == name


@pytest.mark.parametrize("entry, status", [
    (None, "not_in_cache"),
    (NeighborEntry(12, GW, 1, 0, b""), "neighbor_unresolved"),           # incomplete
    (NeighborEntry(12, GW, 0, 0, MAC), "neighbor_unreachable"),
    (NeighborEntry(12, GW, 5, t.NEIGHBOR_FLAG_UNREACHABLE, MAC), "neighbor_unreachable"),
    (NeighborEntry(13, GW, 5, 0, MAC), "neighbor_mismatch"),
    (NeighborEntry(12, "10.20.30.9", 5, 0, MAC), "neighbor_mismatch"),
    (NeighborEntry(12, GW, 5, 0, b"\x00" * 6), "invalid_address"),
    (NeighborEntry(12, GW, 5, 0, b"\xff" * 6), "invalid_address"),
    (NeighborEntry(12, GW, 5, 0, b"\x01\x00\x5e\x00\x00\x01"), "invalid_address"),
    (NeighborEntry(12, GW, 5, 0, MAC + b"\x00\x00"), "not_ethernet_address"),
    (NativeError("GetIpNetEntry2", t.ERROR_ACCESS_DENIED), "permission_denied"),
    (NativeError("GetIpNetEntry2", t.ERROR_FILE_NOT_FOUND), "interface_not_found"),
    (NativeError("GetIpNetEntry2", t.ERROR_INVALID_PARAMETER), "api_error"),
    (NativeUnavailable(), "native_unavailable"),
])
def test_missing_or_invalid_entries_give_none(entry, status):
    a = discover(GatewayFake(entry))
    assert a.details["gateway_identity"] is None
    assert a.details["gateway_identity_status"] == status in gateway.STATUSES


@pytest.mark.parametrize("key", [NativeError("MachineGuid", 2), b"", None])
def test_no_key_no_identity(key):
    a = discover(GatewayFake(key=key))
    assert a.details["gateway_identity"] is None
    assert a.details["gateway_identity_status"] == "key_unavailable"


@pytest.mark.parametrize("gateways, unicast, status", [
    ([], [uni("10.20.30.40")], "no_ipv4_gateway"),
    (["fe80::1"], [uni("2001:db8::40", 64)], "no_ipv4_gateway"),
    (["198.51.100.1"], [uni("198.51.100.40")], "gateway_not_private"),   # public / TEST-NET
    (["100.64.0.1"], [uni("100.64.0.40", 10)], "gateway_not_private"),   # CGNAT
    (["10.99.0.1"], [uni("10.20.30.40")], "gateway_not_on_link"),
])
def test_gateway_must_be_private_ipv4_and_on_link(gateways, unicast, status):
    fake = GatewayFake()
    fake.addresses = [gaa(12, ETH_GUID, unicast, gateways)]
    a = discover(fake)
    assert a.details["gateway_identity"] is None
    assert a.details["gateway_identity_status"] == status
    assert fake.lookups == []                    # nothing read when validation fails


def test_down_adapter_is_not_looked_up():
    fake = GatewayFake()
    fake.rows = [if_row(12, ETH_GUID, oper=2, media=t.MEDIA_DISCONNECTED)]
    a = discover(fake)
    assert a.details["gateway_identity_status"] == "interface_down" and fake.lookups == []


def test_plain_fake_without_neighbor_support_fails_closed():
    fake = FakeBackend()
    fake.rows = [if_row(12, ETH_GUID)]
    fake.addresses = [gaa(12, ETH_GUID, [uni("10.20.30.40")], [GW])]
    (a,) = native.discover(backend=fake)
    assert a.details["gateway_identity"] is None
    assert a.details["gateway_identity_status"] == "api_error"


def test_valid_mac_rules():
    assert gateway.valid_mac(MAC)
    assert not gateway.valid_mac(MAC[:5]) and not gateway.valid_mac(b"\x00" * 6)
    assert not gateway.valid_mac(b"\x03" + MAC[1:])          # group bit


@pytest.mark.skipif(ctypes.sizeof(ctypes.c_void_p) != 8, reason="layout pinned for x64")
def test_mib_ipnet_row2_layout_matches_msvc():
    r = t.MIB_IPNET_ROW2
    assert ctypes.sizeof(r) == 88
    assert [getattr(r, f).offset for f in ("InterfaceIndex", "InterfaceLuid", "PhysicalAddress",
                                          "PhysicalAddressLength", "State", "Flags",
                                          "ReachabilityTime")] == [28, 32, 40, 72, 76, 80, 84]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_live_identity_is_read_only_and_well_formed():
    for a in native.discover():
        status = a.details["gateway_identity_status"]
        assert status in gateway.STATUSES
        ident = a.details["gateway_identity"]
        assert (ident is None) == (status != "ok")
        if ident is not None:
            assert len(ident) == 64 and int(ident, 16) >= 0
