"""Windows calls behind the native layer.

``WinBackend`` turns IP Helper, ICMP, Native Wifi and Windows Event Log calls
into the plain records of ``_records``. It never changes system state: every
call is a read, except ``icmp_echo`` which sends exactly one echo request with
an explicit source address. ``UnsupportedBackend`` stands in on other
platforms so imports stay safe and every call fails closed.
"""
from __future__ import annotations

import ctypes
import ipaddress
import socket
import struct
import sys
import threading
from ctypes import (POINTER, byref, c_int32, c_uint8, c_uint16, c_uint32, c_uint64, c_void_p,
                    cast, sizeof)
from typing import Callable

from . import _ctypes as t
from ._records import (AdapterAddresses, EchoReply, IfRow, IpInterface, NativeError,
                       NativeUnavailable, NeighborEntry, RouteRow, Unicast, WlanConnection, WlanInterface,
                       WlanRealtime)

INVALID_HANDLE = c_void_p(-1).value


# ---------------------------------------------------------------- conversions
def sockaddr_to_ip(ptr: int) -> tuple[int, str, int]:
    """(family 4|6|0, address without scope, scope id) from a SOCKADDR pointer."""
    if not ptr:
        return 0, "", 0
    family = c_uint16.from_address(ptr).value
    if family == t.AF_INET:
        sin = t.SOCKADDR_IN.from_address(ptr)
        return 4, socket.inet_ntop(socket.AF_INET, bytes(sin.sin_addr)), 0
    if family == t.AF_INET6:
        sin6 = t.SOCKADDR_IN6.from_address(ptr)
        return 6, socket.inet_ntop(socket.AF_INET6, bytes(sin6.sin6_addr)), sin6.sin6_scope_id
    return 0, "", 0


def inet_to_ip(sa: t.SOCKADDR_INET) -> tuple[int, str, int]:
    return sockaddr_to_ip(ctypes.addressof(sa))


def ip_to_inet(address: str, scope_id: int = 0) -> t.SOCKADDR_INET:
    ip = ipaddress.ip_address(address)
    sa = t.SOCKADDR_INET()
    if ip.version == 4:
        sa.Ipv4.sin_family = t.AF_INET
        sa.Ipv4.sin_addr[:] = list(ip.packed)
    else:
        sa.Ipv6.sin6_family = t.AF_INET6
        sa.Ipv6.sin6_addr[:] = list(ip.packed)
        sa.Ipv6.sin6_scope_id = scope_id
    return sa


def _unspecified(address: str) -> bool:
    return address in ("", "0.0.0.0", "::")


class UnsupportedBackend:
    """Used off Windows: every call raises NativeUnavailable."""

    name = "unsupported"

    def __getattr__(self, item):
        def fail(*_a, **_k):
            raise NativeUnavailable()
        return fail


class WinBackend:
    name = "windows"

    def __init__(self):
        if sys.platform != "win32":
            raise NativeUnavailable()
        try:
            self.ip = ctypes.WinDLL("iphlpapi", use_last_error=True)
        except OSError as exc:
            raise NativeUnavailable(f"iphlpapi.dll could not be loaded: {exc}") from None
        self._lock = threading.Lock()
        self._gaa_size = 32768
        self._wlan = None
        self._wlan_handle = None
        self._wlan_lock = threading.Lock()
        self._wevt = None
        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._bind_iphlpapi()

    # ------------------------------------------------------------- prototypes
    def _proto(self, dll, name, restype, *argtypes, optional=False):
        try:
            fn = getattr(dll, name)
        except AttributeError:
            if optional:
                return None
            raise NativeUnavailable(f"{name} is not exported by this Windows version") from None
        fn.restype, fn.argtypes = restype, list(argtypes)
        return fn

    def _bind_iphlpapi(self):
        p, ip = self._proto, self.ip
        self.GetIfTable2Ex = p(ip, "GetIfTable2Ex", c_uint32, c_int32,
                               POINTER(POINTER(t.MIB_IF_TABLE2)))
        self.GetIfEntry2Ex = p(ip, "GetIfEntry2Ex", c_uint32, c_int32, POINTER(t.MIB_IF_ROW2))
        self.FreeMibTable = p(ip, "FreeMibTable", None, c_void_p)
        self.GetAdaptersAddresses = p(ip, "GetAdaptersAddresses", c_uint32, c_uint32, c_uint32,
                                      c_void_p, c_void_p, POINTER(c_uint32))
        self.GetIpInterfaceTable = p(ip, "GetIpInterfaceTable", c_uint32, c_uint16,
                                     POINTER(POINTER(t.MIB_IPINTERFACE_TABLE)))
        self.InitializeIpInterfaceEntry = p(ip, "InitializeIpInterfaceEntry", None,
                                            POINTER(t.MIB_IPINTERFACE_ROW))
        self.GetIpInterfaceEntry = p(ip, "GetIpInterfaceEntry", c_uint32,
                                     POINTER(t.MIB_IPINTERFACE_ROW))
        self.InitializeUnicastIpAddressEntry = p(ip, "InitializeUnicastIpAddressEntry", None,
                                                 POINTER(t.MIB_UNICASTIPADDRESS_ROW))
        self.GetUnicastIpAddressEntry = p(ip, "GetUnicastIpAddressEntry", c_uint32,
                                          POINTER(t.MIB_UNICASTIPADDRESS_ROW))
        self.GetBestRoute2 = p(ip, "GetBestRoute2", c_uint32, POINTER(c_uint64), c_uint32,
                               POINTER(t.SOCKADDR_INET), POINTER(t.SOCKADDR_INET), c_uint32,
                               POINTER(t.MIB_IPFORWARD_ROW2), POINTER(t.SOCKADDR_INET))
        self.GetIpNetEntry2 = p(ip, "GetIpNetEntry2", c_uint32, POINTER(t.MIB_IPNET_ROW2))
        self.GetIpForwardTable2 = p(ip, "GetIpForwardTable2", c_uint32, c_uint16,
                                    POINTER(POINTER(t.MIB_IPFORWARD_TABLE2)))
        self.IcmpCreateFile = p(ip, "IcmpCreateFile", c_void_p)
        self.Icmp6CreateFile = p(ip, "Icmp6CreateFile", c_void_p)
        self.IcmpCloseHandle = p(ip, "IcmpCloseHandle", c_int32, c_void_p)
        self.IcmpSendEcho2Ex = p(ip, "IcmpSendEcho2Ex", c_uint32, c_void_p, c_void_p, c_void_p,
                                 c_void_p, c_uint32, c_uint32, c_void_p, c_uint16, c_void_p,
                                 c_void_p, c_uint32, c_uint32)
        self.Icmp6SendEcho2 = p(ip, "Icmp6SendEcho2", c_uint32, c_void_p, c_void_p, c_void_p,
                                c_void_p, POINTER(t.SOCKADDR_IN6), POINTER(t.SOCKADDR_IN6),
                                c_void_p, c_uint16, c_void_p, c_void_p, c_uint32, c_uint32)
        self.CHANGE_CALLBACK = ctypes.WINFUNCTYPE(None, c_void_p, c_void_p, c_int32)
        self.NotifyIpInterfaceChange = p(ip, "NotifyIpInterfaceChange", c_uint32, c_uint16,
                                         self.CHANGE_CALLBACK, c_void_p, c_uint8,
                                         POINTER(c_void_p))
        self.NotifyUnicastIpAddressChange = p(ip, "NotifyUnicastIpAddressChange", c_uint32,
                                              c_uint16, self.CHANGE_CALLBACK, c_void_p, c_uint8,
                                              POINTER(c_void_p))
        self.NotifyRouteChange2 = p(ip, "NotifyRouteChange2", c_uint32, c_uint16,
                                    self.CHANGE_CALLBACK, c_void_p, c_uint8, POINTER(c_void_p))
        self.CancelMibChangeNotify2 = p(ip, "CancelMibChangeNotify2", c_uint32, c_void_p)

    # ------------------------------------------------------------- interfaces
    @staticmethod
    def _if_row(r: t.MIB_IF_ROW2, stats: bool) -> IfRow:
        counters = None
        if stats:
            counters = {name: int(getattr(r, name)) for name in (
                "InOctets", "InUcastPkts", "InNUcastPkts", "InDiscards", "InErrors",
                "InUnknownProtos", "OutOctets", "OutUcastPkts", "OutNUcastPkts", "OutDiscards",
                "OutErrors", "OutQLen")}
        return IfRow(index=r.InterfaceIndex, luid=r.InterfaceLuid,
                     guid=t.guid_str(r.InterfaceGuid), alias=t.wstr(r.Alias),
                     description=t.wstr(r.Description), if_type=r.Type,
                     media_type=r.MediaType, physical_medium=r.PhysicalMediumType,
                     oper_status=r.OperStatus, admin_status=r.AdminStatus,
                     media_connect=r.MediaConnectState,
                     flags=r.InterfaceAndOperStatusFlags,
                     mac=t.mac_str(r.PhysicalAddress, r.PhysicalAddressLength), mtu=r.Mtu,
                     tx_speed_bps=r.TransmitLinkSpeed, rx_speed_bps=r.ReceiveLinkSpeed,
                     tunnel_type=r.TunnelType, stats=counters)

    def if_table(self) -> list[IfRow]:
        table = POINTER(t.MIB_IF_TABLE2)()
        err = self.GetIfTable2Ex(t.MIB_IF_TABLE_NORMAL_WITHOUT_STATISTICS, byref(table))
        if err:
            raise NativeError("GetIfTable2Ex", err)
        try:
            count = table.contents.NumEntries
            base = ctypes.addressof(table.contents) + t.MIB_IF_TABLE2.Table.offset
            rows = (t.MIB_IF_ROW2 * count).from_address(base)
            return [self._if_row(r, False) for r in rows]
        finally:
            self.FreeMibTable(table)

    def if_entry(self, index: int, statistics: bool = True) -> IfRow | None:
        row = t.MIB_IF_ROW2()
        row.InterfaceIndex = index
        level = t.MIB_IF_ENTRY_NORMAL if statistics else t.MIB_IF_ENTRY_NORMAL_WITHOUT_STATISTICS
        err = self.GetIfEntry2Ex(level, byref(row))
        if err in (t.ERROR_FILE_NOT_FOUND, t.ERROR_NOT_FOUND):
            return None
        if err:
            raise NativeError("GetIfEntry2Ex", err)
        return self._if_row(row, statistics)

    def adapter_addresses(self) -> list[AdapterAddresses]:
        flags = t.GAA_FLAG_SKIP_ANYCAST | t.GAA_FLAG_SKIP_MULTICAST | t.GAA_FLAG_INCLUDE_GATEWAYS
        size = c_uint32(self._gaa_size)
        for _ in range(5):
            buf = ctypes.create_string_buffer(size.value)
            err = self.GetAdaptersAddresses(t.AF_UNSPEC, flags, None, buf, byref(size))
            if err == t.ERROR_BUFFER_OVERFLOW:
                continue
            if err == t.ERROR_NO_DATA:
                return []
            if err:
                raise NativeError("GetAdaptersAddresses", err)
            break
        else:
            raise NativeError("GetAdaptersAddresses", t.ERROR_BUFFER_OVERFLOW)
        self._gaa_size = max(self._gaa_size, size.value)
        out = []
        node = cast(buf, POINTER(t.IP_ADAPTER_ADDRESSES_LH))
        while node:
            a = node.contents
            out.append(self._adapter(a))
            node = a.Next
        return out

    @staticmethod
    def _wide(ptr) -> str:
        return ctypes.wstring_at(ptr) if ptr else ""

    def _adapter(self, a: t.IP_ADAPTER_ADDRESSES_LH) -> AdapterAddresses:
        unicast = []
        u = a.FirstUnicastAddress
        while u:
            row = u.contents
            fam, addr, scope = sockaddr_to_ip(row.Address.lpSockaddr)
            if fam:
                unicast.append(Unicast(
                    address=addr, family=fam, prefix=row.OnLinkPrefixLength,
                    dad_state=row.DadState, prefix_origin=row.PrefixOrigin,
                    suffix_origin=row.SuffixOrigin, valid_lifetime=row.ValidLifetime,
                    preferred_lifetime=row.PreferredLifetime,
                    transient=bool(row.Flags & t.IP_ADAPTER_ADDRESS_TRANSIENT), scope_id=scope))
            u = row.Next
        gateways = self._simple_list(a.FirstGatewayAddress)
        dns = self._simple_list(a.FirstDnsServerAddress)
        _, dhcp4, _ = sockaddr_to_ip(a.Dhcpv4Server.lpSockaddr)
        return AdapterAddresses(
            index=a.IfIndex, ipv6_index=a.Ipv6IfIndex,
            guid=(a.AdapterName or b"").decode("ascii", "replace").upper(),
            friendly_name=self._wide(a.FriendlyName), description=self._wide(a.Description),
            if_type=a.IfType, oper_status=a.OperStatus,
            mac=t.mac_str(a.PhysicalAddress, a.PhysicalAddressLength), mtu=a.Mtu,
            flags=a.Flags, luid=a.Luid, tx_speed_bps=a.TransmitLinkSpeed,
            rx_speed_bps=a.ReceiveLinkSpeed, ipv4_metric=a.Ipv4Metric,
            ipv6_metric=a.Ipv6Metric, unicast=tuple(unicast), gateways=tuple(gateways),
            dns=tuple(dns), dns_suffix=self._wide(a.DnsSuffix), dhcp4_server=dhcp4,
            connection_type=a.ConnectionType, tunnel_type=a.TunnelType)

    @staticmethod
    def _simple_list(node) -> list[str]:
        out = []
        while node:
            row = node.contents
            fam, addr, _scope = sockaddr_to_ip(row.Address.lpSockaddr)
            if fam:
                out.append(addr)
            node = row.Next
        return out

    # ---------------------------------------------------------- IP interfaces
    @staticmethod
    def _ipif(r: t.MIB_IPINTERFACE_ROW) -> IpInterface:
        return IpInterface(index=r.InterfaceIndex, family=4 if r.Family == t.AF_INET else 6,
                           connected=bool(r.Connected), forwarding=bool(r.ForwardingEnabled),
                           weak_host_send=bool(r.WeakHostSend),
                           weak_host_receive=bool(r.WeakHostReceive), metric=r.Metric,
                           nl_mtu=r.NlMtu, automatic_metric=bool(r.UseAutomaticMetric),
                           disable_default_routes=bool(r.DisableDefaultRoutes))

    def ip_interfaces(self) -> list[IpInterface]:
        table = POINTER(t.MIB_IPINTERFACE_TABLE)()
        err = self.GetIpInterfaceTable(t.AF_UNSPEC, byref(table))
        if err == t.ERROR_NOT_FOUND:
            return []
        if err:
            raise NativeError("GetIpInterfaceTable", err)
        try:
            count = table.contents.NumEntries
            base = ctypes.addressof(table.contents) + t.MIB_IPINTERFACE_TABLE.Table.offset
            return [self._ipif(r) for r in (t.MIB_IPINTERFACE_ROW * count).from_address(base)]
        finally:
            self.FreeMibTable(table)

    def ip_interface(self, index: int, family: int) -> IpInterface | None:
        row = t.MIB_IPINTERFACE_ROW()
        self.InitializeIpInterfaceEntry(byref(row))
        row.Family = t.AF_INET if family == 4 else t.AF_INET6
        row.InterfaceIndex = index
        err = self.GetIpInterfaceEntry(byref(row))
        if err in (t.ERROR_NOT_FOUND, t.ERROR_FILE_NOT_FOUND):
            return None
        if err:
            raise NativeError("GetIpInterfaceEntry", err)
        return self._ipif(row)

    def unicast_entry(self, index: int, address: str, scope_id: int = 0) -> Unicast | None:
        row = t.MIB_UNICASTIPADDRESS_ROW()
        self.InitializeUnicastIpAddressEntry(byref(row))
        row.Address = ip_to_inet(address, scope_id)
        row.InterfaceIndex = index
        err = self.GetUnicastIpAddressEntry(byref(row))
        if err in (t.ERROR_NOT_FOUND, t.ERROR_FILE_NOT_FOUND):
            return None
        if err:
            raise NativeError("GetUnicastIpAddressEntry", err)
        fam, addr, scope = inet_to_ip(row.Address)
        return Unicast(address=addr, family=fam, prefix=row.OnLinkPrefixLength,
                       dad_state=row.DadState, prefix_origin=row.PrefixOrigin,
                       suffix_origin=row.SuffixOrigin, valid_lifetime=row.ValidLifetime,
                       preferred_lifetime=row.PreferredLifetime, scope_id=scope)

    # --------------------------------------------------------- neighbor cache
    def neighbor(self, index: int, address: str) -> NeighborEntry | None:
        """Existing neighbor cache entry for (index, address); None when absent.

        GetIpNetEntry2 only reads the cache. It never resolves: no ARP/ND is
        sent (that is ResolveIpNetEntry2, which this module never calls).
        """
        row = t.MIB_IPNET_ROW2()
        row.Address = ip_to_inet(address, index if ipaddress.ip_address(address).is_link_local
                                 else 0)
        row.InterfaceIndex = index
        err = self.GetIpNetEntry2(byref(row))
        if err == t.ERROR_NOT_FOUND:
            return None
        if err:
            raise NativeError("GetIpNetEntry2", err)
        length = min(row.PhysicalAddressLength, 32)
        return NeighborEntry(index=row.InterfaceIndex, address=inet_to_ip(row.Address)[1],
                             state=row.State, flags=row.Flags,
                             physical=bytes(row.PhysicalAddress)[:length])

    def identity_key(self) -> bytes:
        """Machine-local HMAC key: SHA-256 of the MachineGuid value under HKLM SOFTWARE/Microsoft/Cryptography
        (read-only). Hashes made with it only compare on this install."""
        if getattr(self, "_identity_key", None) is None:
            import hashlib
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                    r"SOFTWARE\Microsoft\Cryptography", 0,
                                    winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                    value, _ = winreg.QueryValueEx(key, "MachineGuid")
            except OSError as exc:
                raise NativeError("MachineGuid", getattr(exc, "winerror", None) or
                                  t.ERROR_FILE_NOT_FOUND) from None
            if not str(value).strip():
                raise NativeError("MachineGuid", t.ERROR_FILE_NOT_FOUND)
            self._identity_key = hashlib.sha256(b"VERA-NOC key v1|" +
                                                str(value).strip().lower().encode()).digest()
        return self._identity_key

    # ----------------------------------------------------------------- routes
    @staticmethod
    def _route(r: t.MIB_IPFORWARD_ROW2) -> RouteRow:
        fam, prefix, _ = inet_to_ip(r.DestinationPrefix.Prefix)
        _, hop, _ = inet_to_ip(r.NextHop)
        length = r.DestinationPrefix.PrefixLength
        return RouteRow(index=r.InterfaceIndex, luid=r.InterfaceLuid, family=fam,
                        prefix=f"{prefix}/{length}", prefix_length=length,
                        next_hop="" if _unspecified(hop) else hop, metric=r.Metric,
                        protocol=r.Protocol, origin=r.Origin, loopback=bool(r.Loopback))

    def best_route(self, index: int, source: str, destination: str,
                   scope_id: int = 0) -> tuple[int, RouteRow | None, str]:
        src = ip_to_inet(source, scope_id if ipaddress.ip_address(source).is_link_local else 0)
        dst = ip_to_inet(destination,
                         scope_id if ipaddress.ip_address(destination).is_link_local else 0)
        row = t.MIB_IPFORWARD_ROW2()
        best = t.SOCKADDR_INET()
        err = self.GetBestRoute2(None, index, byref(src), byref(dst), 0, byref(row), byref(best))
        if err:
            return err, None, ""
        return 0, self._route(row), inet_to_ip(best)[1]

    def default_routes(self) -> list[RouteRow]:
        """Routes whose prefix length is 0 or 1 (default and split-default)."""
        table = POINTER(t.MIB_IPFORWARD_TABLE2)()
        err = self.GetIpForwardTable2(t.AF_UNSPEC, byref(table))
        if err == t.ERROR_NOT_FOUND:
            return []
        if err:
            raise NativeError("GetIpForwardTable2", err)
        try:
            count = table.contents.NumEntries
            base = ctypes.addressof(table.contents) + t.MIB_IPFORWARD_TABLE2.Table.offset
            rows = (t.MIB_IPFORWARD_ROW2 * count).from_address(base)
            return [self._route(r) for r in rows if r.DestinationPrefix.PrefixLength <= 1]
        finally:
            self.FreeMibTable(table)

    # ------------------------------------------------------------------- ICMP
    def icmp_echo(self, source: str, destination: str, scope_id: int, timeout_ms: int,
                  payload: bytes) -> EchoReply:
        """Send one echo request from ``source`` and wait up to ``timeout_ms``."""
        v6 = ipaddress.ip_address(destination).version == 6
        handle = (self.Icmp6CreateFile if v6 else self.IcmpCreateFile)()
        if not handle or handle == INVALID_HANDLE:
            raise NativeError("Icmp6CreateFile" if v6 else "IcmpCreateFile",
                              ctypes.get_last_error())
        header = t.ICMPV6_ECHO_REPLY_SIZE if v6 else t.ICMP_ECHO_REPLY_SIZE
        size = header + len(payload) + 8 + t.IO_STATUS_BLOCK_SIZE + 64
        reply = ctypes.create_string_buffer(size)
        request = ctypes.create_string_buffer(payload, len(payload))
        try:
            ctypes.set_last_error(0)
            if v6:
                src = t.SOCKADDR_IN6(t.AF_INET6, 0, 0)
                src.sin6_addr[:] = list(ipaddress.IPv6Address(source).packed)
                src.sin6_scope_id = scope_id if ipaddress.ip_address(source).is_link_local else 0
                dst = t.SOCKADDR_IN6(t.AF_INET6, 0, 0)
                dst.sin6_addr[:] = list(ipaddress.IPv6Address(destination).packed)
                dst.sin6_scope_id = (scope_id if ipaddress.ip_address(destination).is_link_local
                                     else 0)
                count = self.Icmp6SendEcho2(handle, None, None, None, byref(src), byref(dst),
                                            request, len(payload), None, reply, size, timeout_ms)
            else:
                src = int.from_bytes(socket.inet_aton(source), "little")
                dst = int.from_bytes(socket.inet_aton(destination), "little")
                count = self.IcmpSendEcho2Ex(handle, None, None, None, src, dst, request,
                                             len(payload), None, reply, size, timeout_ms)
            last_error = ctypes.get_last_error() if count == 0 else 0
        finally:
            self.IcmpCloseHandle(handle)
        return parse_echo_reply(reply.raw, v6, count, last_error, payload)

    # ------------------------------------------------------------ NDIS state
    def link_state(self, guid: str) -> dict:
        """OID_GEN_LINK_STATE via IOCTL_NDIS_QUERY_GLOBAL_STATS (read-only query).

        Opens the adapter's NDIS device with zero access rights (no admin needed)
        and returns NDIS_LINK_STATE: connect state, duplex, link speeds.
        """
        k = self._kernel
        if not hasattr(self, "_CreateFileW"):
            self._CreateFileW = self._proto(k, "CreateFileW", c_void_p, ctypes.c_wchar_p,
                                            c_uint32, c_uint32, c_void_p, c_uint32, c_uint32,
                                            c_void_p)
            self._DeviceIoControl = self._proto(k, "DeviceIoControl", c_int32, c_void_p,
                                                c_uint32, c_void_p, c_uint32, c_void_p,
                                                c_uint32, POINTER(c_uint32), c_void_p)
            self._CloseHandle = self._proto(k, "CloseHandle", c_int32, c_void_p)
        path = "\\\\.\\" + guid
        handle = self._CreateFileW(path, 0, 3, None, 3, 0, None)  # share R|W, OPEN_EXISTING
        if not handle or handle == INVALID_HANDLE:
            raise NativeError("CreateFileW(NDIS)", ctypes.get_last_error())
        try:
            request = struct.pack("<I", t.OID_GEN_LINK_STATE)
            out = ctypes.create_string_buffer(64)
            used = c_uint32()
            if not self._DeviceIoControl(handle, t.IOCTL_NDIS_QUERY_GLOBAL_STATS, request, 4,
                                         out, 64, byref(used), None):
                raise NativeError("DeviceIoControl(OID_GEN_LINK_STATE)",
                                  ctypes.get_last_error())
            return parse_link_state(out.raw[:used.value])
        finally:
            self._CloseHandle(handle)

    # ---------------------------------------------------- change notification
    def register_changes(self, callback: Callable[[str, int, int], None]) -> Callable[[], None]:
        """Register IP interface, unicast address and route change callbacks.

        ``callback(kind, notification_type, 0)`` runs on a system thread and must
        be quick. Returns a function that cancels all registrations.
        """
        handles, keep = [], []

        def make(kind):
            def cb(_ctx, _row, ntype):
                try:
                    callback(kind, int(ntype), 0)
                except Exception:
                    pass
            fn = self.CHANGE_CALLBACK(cb)
            keep.append(fn)
            return fn

        try:
            for kind, api in (("interface", self.NotifyIpInterfaceChange),
                              ("address", self.NotifyUnicastIpAddressChange),
                              ("route", self.NotifyRouteChange2)):
                h = c_void_p()
                err = api(t.AF_UNSPEC, make(kind), None, 0, byref(h))
                if err:
                    raise NativeError(api.__name__, err)
                handles.append(h)
        except Exception:
            for h in handles:
                self.CancelMibChangeNotify2(h)
            raise

        def cancel():
            while handles:
                self.CancelMibChangeNotify2(handles.pop())
            keep.clear()
        return cancel

    # ------------------------------------------------------------------- WLAN
    def _wlan_api(self):
        if self._wlan is None:
            try:
                dll = ctypes.WinDLL("wlanapi", use_last_error=True)
            except OSError:
                raise NativeError("wlanapi", t.ERROR_SERVICE_DOES_NOT_EXIST,
                                  "wlanapi.dll is not installed") from None
            p = self._proto
            self.WlanOpenHandle = p(dll, "WlanOpenHandle", c_uint32, c_uint32, c_void_p,
                                    POINTER(c_uint32), POINTER(c_void_p))
            self.WlanCloseHandle = p(dll, "WlanCloseHandle", c_uint32, c_void_p, c_void_p)
            self.WlanEnumInterfaces = p(dll, "WlanEnumInterfaces", c_uint32, c_void_p, c_void_p,
                                        POINTER(POINTER(t.WLAN_INTERFACE_INFO_LIST)))
            self.WlanQueryInterface = p(dll, "WlanQueryInterface", c_uint32, c_void_p,
                                        POINTER(t.GUID), c_int32, c_void_p, POINTER(c_uint32),
                                        POINTER(c_void_p), POINTER(c_int32))
            self.WlanFreeMemory = p(dll, "WlanFreeMemory", None, c_void_p)
            self._wlan = dll
        if self._wlan_handle is None:
            negotiated, handle = c_uint32(), c_void_p()
            err = self.WlanOpenHandle(t.WLAN_CLIENT_VERSION_2, None, byref(negotiated),
                                      byref(handle))
            if err:
                raise NativeError("WlanOpenHandle", err)
            self._wlan_handle = handle
        return self._wlan_handle

    def _wlan_call(self, fn):
        """Run fn(handle) under the WLAN lock, reopening once on a stale handle."""
        with self._wlan_lock:
            for attempt in (0, 1):
                handle = self._wlan_api()
                try:
                    return fn(handle)
                except NativeError as exc:
                    if attempt == 0 and exc.code in (t.ERROR_INVALID_HANDLE,
                                                     t.ERROR_SERVICE_NOT_ACTIVE):
                        try:
                            self.WlanCloseHandle(handle, None)
                        except Exception:
                            pass
                        self._wlan_handle = None
                        continue
                    raise

    def wlan_interfaces(self) -> list[WlanInterface]:
        def run(handle):
            lst = POINTER(t.WLAN_INTERFACE_INFO_LIST)()
            err = self.WlanEnumInterfaces(handle, None, byref(lst))
            if err:
                raise NativeError("WlanEnumInterfaces", err)
            try:
                count = lst.contents.dwNumberOfItems
                base = ctypes.addressof(lst.contents) + t.WLAN_INTERFACE_INFO_LIST.InterfaceInfo.offset
                items = (t.WLAN_INTERFACE_INFO * count).from_address(base)
                return [WlanInterface(t.guid_str(i.InterfaceGuid),
                                      t.wstr(i.strInterfaceDescription), i.isState)
                        for i in items]
            finally:
                self.WlanFreeMemory(lst)
        return self._wlan_call(run)

    def _wlan_query(self, guid: str, opcode: int) -> bytes:
        def run(handle):
            g = t.guid_from_str(guid)
            size, data, vtype = c_uint32(), c_void_p(), c_int32()
            err = self.WlanQueryInterface(handle, byref(g), opcode, None, byref(size),
                                          byref(data), byref(vtype))
            if err:
                raise NativeError(f"WlanQueryInterface({opcode})", err)
            try:
                return ctypes.string_at(data, size.value)
            finally:
                self.WlanFreeMemory(data)
        return self._wlan_call(run)

    def location_consent(self) -> str:
        """'deny' if the machine, user or desktop-app location switch reads Deny.

        Read-only registry check of CapabilityAccessManager\\ConsentStore\\location
        (HKLM value, HKCU value, HKCU NonPackaged value). 'allow' when all present
        values are Allow, 'unknown' when none can be read.
        """
        import winreg
        base = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\location"
        seen = []
        for hive, sub in ((winreg.HKEY_LOCAL_MACHINE, base), (winreg.HKEY_CURRENT_USER, base),
                          (winreg.HKEY_CURRENT_USER, base + r"\NonPackaged")):
            try:
                with winreg.OpenKey(hive, sub) as key:
                    value, _ = winreg.QueryValueEx(key, "Value")
            except OSError:
                continue
            seen.append(str(value).lower())
        if "deny" in seen:
            return "deny"
        return "allow" if seen and all(v == "allow" for v in seen) else "unknown"

    def wlan_connection(self, guid: str) -> WlanConnection:
        raw = self._wlan_query(guid, t.WLAN_OPCODE_CURRENT_CONNECTION)
        return parse_wlan_connection(raw)

    def wlan_channel(self, guid: str) -> int:
        raw = self._wlan_query(guid, t.WLAN_OPCODE_CHANNEL_NUMBER)
        return struct.unpack_from("<I", raw)[0]

    def wlan_rssi(self, guid: str) -> int:
        raw = self._wlan_query(guid, t.WLAN_OPCODE_RSSI)
        return struct.unpack_from("<i", raw)[0]

    def wlan_realtime(self, guid: str) -> WlanRealtime:
        raw = self._wlan_query(guid, t.WLAN_OPCODE_REALTIME_CONNECTION_QUALITY)
        return parse_wlan_realtime(raw)

    # ------------------------------------------------------------ Event log
    def _wevt_api(self):
        if self._wevt is None:
            try:
                dll = ctypes.WinDLL("wevtapi", use_last_error=True)
            except OSError:
                raise NativeUnavailable("wevtapi.dll could not be loaded") from None
            p = self._proto
            self.EvtQuery = p(dll, "EvtQuery", c_void_p, c_void_p, ctypes.c_wchar_p,
                              ctypes.c_wchar_p, c_uint32)
            self.EvtNext = p(dll, "EvtNext", c_int32, c_void_p, c_uint32, POINTER(c_void_p),
                             c_uint32, c_uint32, POINTER(c_uint32))
            self.EvtRender = p(dll, "EvtRender", c_int32, c_void_p, c_void_p, c_uint32, c_uint32,
                               c_void_p, POINTER(c_uint32), POINTER(c_uint32))
            self.EvtClose = p(dll, "EvtClose", c_int32, c_void_p)
            self._wevt = dll
        return self._wevt

    def query_events(self, query_xml: str, limit: int) -> tuple[list[str], bool]:
        """Run a structured XML query; returns (event XML strings, truncated)."""
        self._wevt_api()
        results = self.EvtQuery(None, None, query_xml,
                                t.EVT_QUERY_CHANNEL_PATH | t.EVT_QUERY_FORWARD_DIRECTION)
        if not results:
            raise NativeError("EvtQuery", ctypes.get_last_error())
        out: list[str] = []
        buf = ctypes.create_unicode_buffer(4096)
        try:
            batch = (c_void_p * 32)()
            while True:
                returned = c_uint32()
                if not self.EvtNext(results, 32, batch, 2000, 0, byref(returned)):
                    err = ctypes.get_last_error()
                    if err == t.ERROR_NO_MORE_ITEMS:
                        return out, False
                    raise NativeError("EvtNext", err)
                handles = [batch[i] for i in range(returned.value)]
                try:
                    for h in handles:
                        if len(out) >= limit:
                            return out, True
                        buf, text = self._render(h, buf)
                        out.append(text)
                finally:
                    for h in handles:
                        self.EvtClose(h)
        finally:
            self.EvtClose(results)

    def _render(self, handle, buf):
        used, props = c_uint32(), c_uint32()
        if not self.EvtRender(None, handle, t.EVT_RENDER_EVENT_XML, sizeof(buf), buf,
                              byref(used), byref(props)):
            err = ctypes.get_last_error()
            if err != t.ERROR_INSUFFICIENT_BUFFER:
                raise NativeError("EvtRender", err)
            buf = ctypes.create_unicode_buffer(used.value // 2 + 64)
            if not self.EvtRender(None, handle, t.EVT_RENDER_EVENT_XML, sizeof(buf), buf,
                                  byref(used), byref(props)):
                raise NativeError("EvtRender", ctypes.get_last_error())
        return buf, buf.value


# ------------------------------------------------------------- pure parsers
def parse_link_state(raw: bytes) -> dict:
    """NDIS_LINK_STATE revision 1 (40 bytes, ntddndis.h)."""
    if len(raw) < 40:
        raise NativeError("OID_GEN_LINK_STATE", t.ERROR_INSUFFICIENT_BUFFER, "short reply")
    otype, revision, size, connect, duplex = struct.unpack_from("<BBHii", raw)
    xmit, rcv = struct.unpack_from("<QQ", raw, 16)
    if otype != t.NDIS_OBJECT_TYPE_DEFAULT or revision < 1 or size < 40:
        raise NativeError("OID_GEN_LINK_STATE", t.ERROR_INVALID_PARAMETER, "unexpected header")
    return {"media_connect": t.MEDIA_CONNECT_STATE.get(connect, str(connect)),
            "duplex": t.DUPLEX_STATE.get(duplex, str(duplex)),
            "xmit_bps": xmit, "rcv_bps": rcv}


def parse_echo_reply(raw: bytes, v6: bool, count: int, last_error: int,
                     payload: bytes) -> EchoReply:
    """Read Address/Status/RoundTripTime from a reply buffer.

    IPv4: ICMP_ECHO_REPLY and ICMP_ECHO_REPLY32 share offsets 0..15, so the
    reading is independent of which one the system wrote. IPv6: IPV6_ADDRESS_EX
    is packed (port 0, flowinfo 2, address 6..22, scope 22), Status at 28,
    RoundTripTime at 32.
    """
    if count <= 0:
        return EchoReply(count=0, last_error=last_error, status=0, address="", rtt_ms=0)
    if v6:
        address = socket.inet_ntop(socket.AF_INET6, raw[6:22])
        status, rtt = struct.unpack_from("<II", raw, t.ICMPV6_STATUS_OFFSET)
        data_size = 0
        echoed = payload in raw[t.ICMPV6_ECHO_REPLY_SIZE:]
    else:
        address = socket.inet_ntop(socket.AF_INET, raw[0:4])
        status, rtt, data_size = struct.unpack_from("<IIH", raw, 4)
        echoed = payload in raw[16:]
    return EchoReply(count=count, last_error=0, status=status, address=address, rtt_ms=rtt,
                     data_size=data_size, payload_echoed=echoed)


def parse_wlan_connection(raw: bytes) -> WlanConnection:
    c = t.WLAN_CONNECTION_ATTRIBUTES.from_buffer_copy(raw[:sizeof(t.WLAN_CONNECTION_ATTRIBUTES)])
    a, s = c.wlanAssociationAttributes, c.wlanSecurityAttributes
    ssid_len = min(a.dot11Ssid.uSSIDLength, 32)
    return WlanConnection(
        state=c.isState, mode=c.wlanConnectionMode, profile=t.wstr(c.strProfileName),
        ssid=bytes(a.dot11Ssid.ucSSID)[:ssid_len], bss_type=a.dot11BssType,
        bssid=t.mac_str(a.dot11Bssid, 6), phy_type=a.dot11PhyType,
        signal_quality=a.wlanSignalQuality, rx_rate=a.ulRxRate, tx_rate=a.ulTxRate,
        security_enabled=bool(s.bSecurityEnabled), onex_enabled=bool(s.bOneXEnabled),
        auth_algorithm=s.dot11AuthAlgorithm & 0xFFFFFFFF,
        cipher_algorithm=s.dot11CipherAlgorithm & 0xFFFFFFFF)


def parse_wlan_realtime(raw: bytes) -> WlanRealtime:
    head = t.WLAN_REALTIME_CONNECTION_QUALITY
    q = head.from_buffer_copy(raw[:head.linksInfo.offset].ljust(sizeof(head), b"\0"))
    links = []
    link_size = sizeof(t.WLAN_REALTIME_CONNECTION_QUALITY_LINK_INFO)
    for i in range(min(q.ulNumLinks, 16)):
        start = head.linksInfo.offset + i * link_size
        chunk = raw[start:start + link_size]
        if len(chunk) < link_size:
            break
        li = t.WLAN_REALTIME_CONNECTION_QUALITY_LINK_INFO.from_buffer_copy(chunk)
        links.append({"link_id": li.ucLinkID, "rssi_dbm": li.lRssi,
                      "center_frequency_raw": li.ulChannelCenterFrequencyMhz,
                      "bandwidth_raw": li.ulBandwidth})
    return WlanRealtime(phy_type=q.dot11PhyType, link_quality=q.ulLinkQuality,
                        rx_rate=q.ulRxRate, tx_rate=q.ulTxRate, mlo=bool(q.bIsMLOConnection),
                        links=links)


_backend = None
_backend_lock = threading.Lock()


def get_backend():
    global _backend
    with _backend_lock:
        if _backend is None:
            try:
                _backend = WinBackend()
            except NativeUnavailable:
                _backend = UnsupportedBackend()
        return _backend


def set_backend(backend):
    """Replace the process-wide backend (tests). Returns the previous one."""
    global _backend
    with _backend_lock:
        previous, _backend = _backend, backend
    return previous
