"""Fakes for app.native tests: a scriptable backend and record builders.

All addresses are documentation ranges (RFC 5737 / RFC 3849) and all GUIDs and
MAC addresses are made up.
"""
from __future__ import annotations

from app.native import _ctypes as t
from app.native._records import (AdapterAddresses, EchoReply, IfRow, IpInterface, NativeError,
                                 RouteRow, Unicast, WlanConnection, WlanInterface, WlanRealtime)

ETH_GUID = "{11111111-2222-3333-4444-555555555501}"
WIFI_GUID = "{11111111-2222-3333-4444-555555555502}"
VBOX_GUID = "{11111111-2222-3333-4444-555555555503}"
HYPERV_GUID = "{11111111-2222-3333-4444-555555555504}"
BT_GUID = "{11111111-2222-3333-4444-555555555505}"
DIRECT_GUID = "{11111111-2222-3333-4444-555555555506}"
DOCK_GUID = "{11111111-2222-3333-4444-555555555507}"

HW = t.IF_FLAG_HARDWARE | t.IF_FLAG_CONNECTOR_PRESENT


def if_row(index, guid, *, alias="Ethernet", description="Example PCIe GbE Controller",
           if_type=t.IF_TYPE_ETHERNET_CSMACD, medium=t.NDIS_PHYSICAL_MEDIUM_802_3, flags=HW,
           oper=t.IF_OPER_UP, admin=t.NET_IF_ADMIN_UP, media=t.MEDIA_CONNECTED,
           speed=1_000_000_000, stats=None, mac="02:00:00:00:00:01", tunnel_type=0):
    return IfRow(index=index, luid=index << 32, guid=guid, alias=alias, description=description,
                 if_type=if_type, media_type=0, physical_medium=medium, oper_status=oper,
                 admin_status=admin, media_connect=media, flags=flags, mac=mac, mtu=1500,
                 tx_speed_bps=speed, rx_speed_bps=speed, tunnel_type=tunnel_type, stats=stats)


def uni(address, prefix=24, dad=t.DAD_PREFERRED, suffix=3, prefix_origin=3, valid=3600):
    fam = 6 if ":" in address else 4
    return Unicast(address=address, family=fam, prefix=prefix, dad_state=dad,
                   prefix_origin=prefix_origin, suffix_origin=suffix, valid_lifetime=valid,
                   preferred_lifetime=valid if dad == t.DAD_PREFERRED else 0)


def gaa(index, guid, unicast=(), gateways=(), dns=(), *, name="Ethernet",
        flags=t.IP_ADAPTER_DHCP_ENABLED | t.IP_ADAPTER_IPV4_ENABLED | t.IP_ADAPTER_IPV6_ENABLED,
        metric=25, if_type=t.IF_TYPE_ETHERNET_CSMACD):
    return AdapterAddresses(index=index, ipv6_index=index, guid=guid, friendly_name=name,
                            description="", if_type=if_type, oper_status=t.IF_OPER_UP,
                            mac="02:00:00:00:00:01", mtu=1500, flags=flags, luid=index << 32,
                            tx_speed_bps=1_000_000_000, rx_speed_bps=1_000_000_000,
                            ipv4_metric=metric, ipv6_metric=metric, unicast=tuple(unicast),
                            gateways=tuple(gateways), dns=tuple(dns), dhcp4_server="192.0.2.1")


def ipif(index, family=4, *, connected=True, weak=False, forwarding=False, metric=25):
    return IpInterface(index=index, family=family, connected=connected, forwarding=forwarding,
                       weak_host_send=weak, weak_host_receive=False, metric=metric, nl_mtu=1500)


def route_row(index, prefix="0.0.0.0/0", next_hop="192.0.2.1", *, loopback=False, metric=0):
    fam = 6 if ":" in prefix else 4
    return RouteRow(index=index, luid=index << 32, family=fam, prefix=prefix,
                    prefix_length=int(prefix.rsplit("/", 1)[1]), next_hop=next_hop,
                    metric=metric, protocol=3, origin=0, loopback=loopback)


class FakeBackend:
    """Scriptable stand-in for WinBackend. Records every call in ``calls``."""

    name = "fake"

    def __init__(self):
        self.rows: list[IfRow] = []
        self.addresses: list[AdapterAddresses] = []
        self.routes: list[RouteRow] = []
        self.ipifs: list[IpInterface] = []
        self.unicast: dict[tuple[int, str], Unicast] = {}
        self.best: dict = {}             # (index, source, destination) -> (err, row, best)
        self.best_default = None         # callable(index, source, destination) -> tuple
        self.echo: list = []             # queue of EchoReply or Exception
        self.entries: dict[int, IfRow] = {}
        self.link: dict[str, dict] = {}
        self.wlan_ifaces: list[WlanInterface] | Exception = []
        self.wlan_conn: dict[str, WlanConnection | Exception] = {}
        self.wlan_chan: dict[str, int | Exception] = {}
        self.wlan_rssi_v: dict[str, int | Exception] = {}
        self.wlan_rt: dict[str, WlanRealtime | Exception] = {}
        self.event_xml: dict[str, list[str] | Exception] = {}
        self.errors: dict[str, Exception] = {}
        self.calls: list[tuple] = []
        self.registered = None

    def _maybe_fail(self, name):
        if name in self.errors:
            raise self.errors[name]

    # discovery
    def if_table(self):
        self.calls.append(("if_table",))
        self._maybe_fail("if_table")
        return list(self.rows)

    def adapter_addresses(self):
        self.calls.append(("adapter_addresses",))
        self._maybe_fail("adapter_addresses")
        return list(self.addresses)

    def default_routes(self):
        self._maybe_fail("default_routes")
        return list(self.routes)

    def ip_interfaces(self):
        self._maybe_fail("ip_interfaces")
        return list(self.ipifs)

    # routing
    def ip_interface(self, index, family):
        self.calls.append(("ip_interface", index, family))
        self._maybe_fail("ip_interface")
        return next((i for i in self.ipifs if i.index == index and i.family == family), None)

    def unicast_entry(self, index, address, scope_id=0):
        self.calls.append(("unicast_entry", index, address))
        self._maybe_fail("unicast_entry")
        return self.unicast.get((index, address))

    def best_route(self, index, source, destination, scope_id=0):
        self.calls.append(("best_route", index, source, destination))
        self._maybe_fail("best_route")
        key = (index, source, destination)
        if key in self.best:
            value = self.best[key]
            return value(self) if callable(value) else value
        if self.best_default:
            return self.best_default(index, source, destination)
        return (t.ERROR_NOT_FOUND, None, "")

    # icmp
    def icmp_echo(self, source, destination, scope_id, timeout_ms, payload):
        self.calls.append(("icmp_echo", source, destination, scope_id, timeout_ms, len(payload)))
        item = self.echo.pop(0)
        if isinstance(item, Exception):
            raise item
        return item(self) if callable(item) else item

    # counters
    def if_entry(self, index, statistics=True):
        self._maybe_fail("if_entry")
        return self.entries.get(index)

    def link_state(self, guid):
        self._maybe_fail("link_state")
        if guid not in self.link:
            raise NativeError("DeviceIoControl(OID_GEN_LINK_STATE)", t.ERROR_INVALID_PARAMETER)
        return self.link[guid]

    # wlan
    def wlan_interfaces(self):
        if isinstance(self.wlan_ifaces, Exception):
            raise self.wlan_ifaces
        return list(self.wlan_ifaces)

    @staticmethod
    def _get(table, guid):
        if guid not in table:
            raise NativeError("WlanQueryInterface", t.ERROR_NOT_SUPPORTED)
        value = table[guid]
        if isinstance(value, Exception):
            raise value
        return value

    def wlan_connection(self, guid):
        return self._get(self.wlan_conn, guid)

    def wlan_channel(self, guid):
        return self._get(self.wlan_chan, guid)

    def wlan_rssi(self, guid):
        return self._get(self.wlan_rssi_v, guid)

    def wlan_realtime(self, guid):
        return self._get(self.wlan_rt, guid)

    # events
    def query_events(self, query_xml, limit):
        self.calls.append(("query_events", query_xml))
        for channel, value in self.event_xml.items():
            if f'Path="{channel}"' in query_xml:
                if isinstance(value, Exception):
                    raise value
                return list(value[:limit]), len(value) > limit
        return [], False

    # change notifications
    def register_changes(self, callback):
        self.registered = callback

        def cancel():
            self.registered = None
        return cancel


def echo_ok(address, rtt=3):
    return EchoReply(count=1, last_error=0, status=0, address=address, rtt_ms=rtt, data_size=32,
                     payload_echoed=True)


def echo_status(status, address="", count=1):
    return EchoReply(count=count, last_error=0 if count else status, status=status if count else 0,
                     address=address, rtt_ms=0)


def ethernet_world(fake: FakeBackend, *, address="192.0.2.10", gateway="192.0.2.1",
                   index=12, guid=ETH_GUID):
    """One healthy wired adapter with a default route through ``gateway``."""
    fake.rows.append(if_row(index, guid))
    fake.addresses.append(gaa(index, guid, [uni(address)], [gateway], ["192.0.2.53"]))
    fake.ipifs.append(ipif(index, 4))
    fake.unicast[(index, address)] = uni(address)
    fake.routes.append(route_row(index, "0.0.0.0/0", gateway))

    def best(i, src, dst):
        if i == index and src == address:
            if dst.startswith("192.0.2."):
                return (0, route_row(index, "192.0.2.0/24", ""), address)
            return (0, route_row(index, "0.0.0.0/0", gateway), address)
        return (t.ERROR_NOT_FOUND, None, "")
    fake.best_default = best
    return fake
