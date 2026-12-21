"""ctypes layouts for the IP Helper, ICMP, WLAN and event log APIs.

Every structure uses fixed-width integer types (never c_ulong or c_wchar, whose
size differs between Windows and other platforms) so this module imports
anywhere. Layouts follow the Windows SDK 10.0.26100 headers (netioapi.h,
IPTypes.h, IPExport.h, wlanapi.h, ws2ipdef.h) and were checked against
sizeof/offsetof from MSVC for x64; tests/test_native_structs.py pins them.
Nothing in this module loads a DLL.
"""
from __future__ import annotations

import ctypes
from ctypes import (POINTER, Structure, Union, c_int32, c_uint8, c_uint16, c_uint32,
                    c_uint64, c_void_p)

AF_UNSPEC, AF_INET, AF_INET6 = 0, 2, 23

# ---------------------------------------------------------------- Win32 errors
ERROR_SUCCESS = 0
ERROR_FILE_NOT_FOUND = 2
ERROR_ACCESS_DENIED = 5
ERROR_INVALID_HANDLE = 6
ERROR_NOT_ENOUGH_MEMORY = 8
ERROR_NOT_SUPPORTED = 50
ERROR_INVALID_PARAMETER = 87
ERROR_BUFFER_OVERFLOW = 111
ERROR_INSUFFICIENT_BUFFER = 122
ERROR_NO_MORE_ITEMS = 259
ERROR_NO_DATA = 232
ERROR_SERVICE_NOT_ACTIVE = 1062
ERROR_SERVICE_DOES_NOT_EXIST = 1060
ERROR_NOT_FOUND = 1168
ERROR_NETWORK_UNREACHABLE = 1231
ERROR_HOST_UNREACHABLE = 1232
ERROR_INVALID_STATE = 5023
ERROR_NDIS_DOT11_POWER_STATE_INVALID = 0x80342002 & 0xFFFFFFFF
ERROR_EVT_INVALID_QUERY = 15001
ERROR_EVT_CHANNEL_NOT_FOUND = 15007
ERROR_EVT_QUERY_RESULT_STALE = 15011

# ------------------------------------------------------------- enum constants
IF_TYPE_ETHERNET_CSMACD = 6
IF_TYPE_PPP = 23
IF_TYPE_SOFTWARE_LOOPBACK = 24
IF_TYPE_PROP_VIRTUAL = 53
IF_TYPE_IEEE80211 = 71
IF_TYPE_TUNNEL = 131
IF_TYPE_WWANPP = 243
IF_TYPE_WWANPP2 = 244

# NDIS_PHYSICAL_MEDIUM (ntddndis.h)
NDIS_PHYSICAL_MEDIUM_UNSPECIFIED = 0
NDIS_PHYSICAL_MEDIUM_WIRELESS_LAN = 1
NDIS_PHYSICAL_MEDIUM_WIRELESS_WAN = 8
NDIS_PHYSICAL_MEDIUM_NATIVE_802_11 = 9
NDIS_PHYSICAL_MEDIUM_BLUETOOTH = 10
NDIS_PHYSICAL_MEDIUM_802_3 = 14

# MIB_IF_ROW2.InterfaceAndOperStatusFlags (MSVC packs BOOLEAN bit fields LSB first)
IF_FLAG_HARDWARE = 0x01
IF_FLAG_FILTER = 0x02
IF_FLAG_CONNECTOR_PRESENT = 0x04
IF_FLAG_NOT_AUTHENTICATED = 0x08
IF_FLAG_NOT_MEDIA_CONNECTED = 0x10
IF_FLAG_PAUSED = 0x20
IF_FLAG_LOW_POWER = 0x40
IF_FLAG_ENDPOINT = 0x80

IF_OPER_STATUS = {1: "up", 2: "down", 3: "testing", 4: "unknown", 5: "dormant",
                  6: "not_present", 7: "lower_layer_down"}
IF_OPER_UP, IF_OPER_NOT_PRESENT = 1, 6
NET_IF_ADMIN_STATUS = {1: "up", 2: "down", 3: "testing"}
NET_IF_ADMIN_UP = 1
MEDIA_CONNECT_STATE = {0: "unknown", 1: "connected", 2: "disconnected"}
MEDIA_CONNECTED, MEDIA_DISCONNECTED = 1, 2

# NDIS link state query (ntddndis.h, ifdef.h, winioctl.h)
IOCTL_NDIS_QUERY_GLOBAL_STATS = 0x00170002   # CTL_CODE(FILE_DEVICE_PHYSICAL_NETCARD, 0, METHOD_OUT_DIRECT, FILE_ANY_ACCESS)
OID_GEN_LINK_STATE = 0x00010207
NDIS_OBJECT_TYPE_DEFAULT = 0x80
DUPLEX_STATE = {0: "unknown", 1: "half", 2: "full"}

# NL_NEIGHBOR_STATE (nldef.h) and MIB_IPNET_ROW2 flag bits (IsRouter, IsUnreachable)
NEIGHBOR_STATE = {0: "unreachable", 1: "incomplete", 2: "probe", 3: "delay", 4: "stale",
                  5: "reachable", 6: "permanent"}
NEIGHBOR_RESOLVED = frozenset((2, 3, 4, 5, 6))
NEIGHBOR_FLAG_ROUTER, NEIGHBOR_FLAG_UNREACHABLE = 0x01, 0x02

# NL_DAD_STATE / IP_DAD_STATE
DAD_INVALID, DAD_TENTATIVE, DAD_DUPLICATE, DAD_DEPRECATED, DAD_PREFERRED = 0, 1, 2, 3, 4
DAD_STATE = {0: "invalid", 1: "tentative", 2: "duplicate", 3: "deprecated", 4: "preferred"}
PREFIX_ORIGIN = {0: "other", 1: "manual", 2: "well_known", 3: "dhcp", 4: "router_advertisement",
                 16: "unchanged"}
SUFFIX_ORIGIN = {0: "other", 1: "manual", 2: "well_known", 3: "dhcp", 4: "link_layer",
                 5: "random", 16: "unchanged"}
SUFFIX_RANDOM = 5

# GetAdaptersAddresses
GAA_FLAG_SKIP_ANYCAST = 0x0002
GAA_FLAG_SKIP_MULTICAST = 0x0004
GAA_FLAG_INCLUDE_GATEWAYS = 0x0080
IP_ADAPTER_DHCP_ENABLED = 0x0004
IP_ADAPTER_IPV4_ENABLED = 0x0080
IP_ADAPTER_IPV6_ENABLED = 0x0100
IP_ADAPTER_ADDRESS_TRANSIENT = 0x02

# MIB_IF_TABLE_LEVEL / MIB_IF_ENTRY_LEVEL (netioapi.h, Windows 10 1703+)
MIB_IF_TABLE_NORMAL = 0
MIB_IF_TABLE_NORMAL_WITHOUT_STATISTICS = 2
MIB_IF_ENTRY_NORMAL = 0
MIB_IF_ENTRY_NORMAL_WITHOUT_STATISTICS = 2

# ICMP status codes (IPExport.h)
IP_STATUS = {
    0: "IP_SUCCESS", 11001: "IP_BUF_TOO_SMALL", 11002: "IP_DEST_NET_UNREACHABLE",
    11003: "IP_DEST_HOST_UNREACHABLE", 11004: "IP_DEST_PROT_UNREACHABLE",
    11005: "IP_DEST_PORT_UNREACHABLE", 11006: "IP_NO_RESOURCES", 11007: "IP_BAD_OPTION",
    11008: "IP_HW_ERROR", 11009: "IP_PACKET_TOO_BIG", 11010: "IP_REQ_TIMED_OUT",
    11011: "IP_BAD_REQ", 11012: "IP_BAD_ROUTE", 11013: "IP_TTL_EXPIRED_TRANSIT",
    11014: "IP_TTL_EXPIRED_REASSEM", 11015: "IP_PARAM_PROBLEM", 11016: "IP_SOURCE_QUENCH",
    11017: "IP_OPTION_TOO_BIG", 11018: "IP_BAD_DESTINATION", 11040: "IP_DEST_UNREACHABLE",
    11041: "IP_TIME_EXCEEDED", 11042: "IP_BAD_HEADER", 11043: "IP_UNRECOGNIZED_NEXT_HEADER",
    11044: "IP_ICMP_ERROR", 11045: "IP_DEST_SCOPE_MISMATCH", 11050: "IP_GENERAL_FAILURE",
}
IP_STATUS_V6 = {11002: "IP_DEST_NO_ROUTE", 11003: "IP_DEST_ADDR_UNREACHABLE",
                11004: "IP_DEST_PROHIBITED", 11013: "IP_HOP_LIMIT_EXCEEDED",
                11014: "IP_REASSEMBLY_TIME_EXCEEDED", 11015: "IP_PARAMETER_PROBLEM"}

# WLAN (wlanapi.h, wlantypes.h, windot11.h)
WLAN_CLIENT_VERSION_2 = 2
WLAN_OPCODE_INTERFACE_STATE = 6
WLAN_OPCODE_CURRENT_CONNECTION = 7
WLAN_OPCODE_CHANNEL_NUMBER = 8
WLAN_OPCODE_REALTIME_CONNECTION_QUALITY = 19
WLAN_OPCODE_RSSI = 0x10000102
WLAN_INTERFACE_STATE = {0: "not_ready", 1: "connected", 2: "ad_hoc_network_formed",
                        3: "disconnecting", 4: "disconnected", 5: "associating",
                        6: "discovering", 7: "authenticating"}
WLAN_STATE_CONNECTED = 1
WLAN_CONNECTION_MODE = {0: "profile", 1: "temporary_profile", 2: "discovery_secure",
                        3: "discovery_unsecure", 4: "auto", 5: "invalid"}
DOT11_BSS_TYPE = {1: "infrastructure", 2: "independent", 3: "any"}
DOT11_PHY_TYPE = {0: "unknown", 1: "fhss", 2: "dsss", 3: "irbaseband", 4: "802.11a",
                  5: "802.11b", 6: "802.11g", 7: "802.11n", 8: "802.11ac", 9: "802.11ad",
                  10: "802.11ax", 11: "802.11be"}
DOT11_AUTH_ALGO = {1: "open", 2: "shared_key", 3: "wpa", 4: "wpa_psk", 5: "wpa_none",
                   6: "wpa2", 7: "wpa2_psk", 8: "wpa3_enterprise_192", 9: "wpa3_sae",
                   10: "owe", 11: "wpa3_enterprise"}
DOT11_CIPHER_ALGO = {0: "none", 1: "wep40", 2: "tkip", 4: "ccmp", 5: "wep104", 6: "bip",
                     8: "gcmp", 9: "gcmp_256", 10: "ccmp_256", 11: "bip_gmac_128",
                     12: "bip_gmac_256", 13: "bip_cmac_256", 0x100: "use_group", 0x101: "wep"}

# Event log (winevt.h)
EVT_QUERY_CHANNEL_PATH = 0x1
EVT_QUERY_FORWARD_DIRECTION = 0x100
EVT_RENDER_EVENT_XML = 1

# NotifyIpInterfaceChange / MIB_NOTIFICATION_TYPE
MIB_NOTIFICATION_TYPES = {0: "parameter", 1: "add", 2: "delete", 3: "initial"}


# ------------------------------------------------------------------ structures
class GUID(Structure):
    _fields_ = [("Data1", c_uint32), ("Data2", c_uint16), ("Data3", c_uint16),
                ("Data4", c_uint8 * 8)]


def guid_str(g: GUID) -> str:
    d4 = bytes(g.Data4)
    return "{%08X-%04X-%04X-%s-%s}" % (g.Data1, g.Data2, g.Data3, d4[:2].hex().upper(),
                                       d4[2:].hex().upper())


def guid_from_str(text: str) -> GUID:
    import uuid
    u = uuid.UUID(text.strip("{}"))
    g = GUID()
    g.Data1, g.Data2, g.Data3 = u.fields[0], u.fields[1], u.fields[2]
    g.Data4[:] = list(u.bytes[8:])
    return g


class SOCKADDR_IN(Structure):
    _fields_ = [("sin_family", c_uint16), ("sin_port", c_uint16), ("sin_addr", c_uint8 * 4),
                ("sin_zero", c_uint8 * 8)]


class SOCKADDR_IN6(Structure):
    _fields_ = [("sin6_family", c_uint16), ("sin6_port", c_uint16),
                ("sin6_flowinfo", c_uint32), ("sin6_addr", c_uint8 * 16),
                ("sin6_scope_id", c_uint32)]


class SOCKADDR_INET(Union):
    _fields_ = [("Ipv4", SOCKADDR_IN), ("Ipv6", SOCKADDR_IN6), ("si_family", c_uint16)]


class SOCKET_ADDRESS(Structure):
    _fields_ = [("lpSockaddr", c_void_p), ("iSockaddrLength", c_int32)]


class IP_ADDRESS_PREFIX(Structure):
    _fields_ = [("Prefix", SOCKADDR_INET), ("PrefixLength", c_uint8)]


class MIB_IF_ROW2(Structure):
    _fields_ = [
        ("InterfaceLuid", c_uint64), ("InterfaceIndex", c_uint32), ("InterfaceGuid", GUID),
        ("Alias", c_uint16 * 257), ("Description", c_uint16 * 257),
        ("PhysicalAddressLength", c_uint32), ("PhysicalAddress", c_uint8 * 32),
        ("PermanentPhysicalAddress", c_uint8 * 32), ("Mtu", c_uint32), ("Type", c_uint32),
        ("TunnelType", c_int32), ("MediaType", c_int32), ("PhysicalMediumType", c_int32),
        ("AccessType", c_int32), ("DirectionType", c_int32),
        ("InterfaceAndOperStatusFlags", c_uint8), ("OperStatus", c_int32),
        ("AdminStatus", c_int32), ("MediaConnectState", c_int32), ("NetworkGuid", GUID),
        ("ConnectionType", c_int32), ("TransmitLinkSpeed", c_uint64),
        ("ReceiveLinkSpeed", c_uint64), ("InOctets", c_uint64), ("InUcastPkts", c_uint64),
        ("InNUcastPkts", c_uint64), ("InDiscards", c_uint64), ("InErrors", c_uint64),
        ("InUnknownProtos", c_uint64), ("InUcastOctets", c_uint64),
        ("InMulticastOctets", c_uint64), ("InBroadcastOctets", c_uint64),
        ("OutOctets", c_uint64), ("OutUcastPkts", c_uint64), ("OutNUcastPkts", c_uint64),
        ("OutDiscards", c_uint64), ("OutErrors", c_uint64), ("OutUcastOctets", c_uint64),
        ("OutMulticastOctets", c_uint64), ("OutBroadcastOctets", c_uint64),
        ("OutQLen", c_uint64),
    ]


class MIB_IF_TABLE2(Structure):
    _fields_ = [("NumEntries", c_uint32), ("Table", MIB_IF_ROW2 * 1)]


class MIB_IPFORWARD_ROW2(Structure):
    _fields_ = [
        ("InterfaceLuid", c_uint64), ("InterfaceIndex", c_uint32),
        ("DestinationPrefix", IP_ADDRESS_PREFIX), ("NextHop", SOCKADDR_INET),
        ("SitePrefixLength", c_uint8), ("ValidLifetime", c_uint32),
        ("PreferredLifetime", c_uint32), ("Metric", c_uint32), ("Protocol", c_int32),
        ("Loopback", c_uint8), ("AutoconfigureAddress", c_uint8), ("Publish", c_uint8),
        ("Immortal", c_uint8), ("Age", c_uint32), ("Origin", c_int32),
    ]


class MIB_IPFORWARD_TABLE2(Structure):
    _fields_ = [("NumEntries", c_uint32), ("Table", MIB_IPFORWARD_ROW2 * 1)]


class MIB_IPNET_ROW2(Structure):
    """Neighbor (ARP/ND) cache entry; 88 bytes on x64 (MSVC-checked)."""
    _fields_ = [
        ("Address", SOCKADDR_INET), ("InterfaceIndex", c_uint32), ("InterfaceLuid", c_uint64),
        ("PhysicalAddress", c_uint8 * 32), ("PhysicalAddressLength", c_uint32),
        ("State", c_int32), ("Flags", c_uint8), ("ReachabilityTime", c_uint32),
    ]


class MIB_IPINTERFACE_ROW(Structure):
    _fields_ = [
        ("Family", c_uint16), ("InterfaceLuid", c_uint64), ("InterfaceIndex", c_uint32),
        ("MaxReassemblySize", c_uint32), ("InterfaceIdentifier", c_uint64),
        ("MinRouterAdvertisementInterval", c_uint32),
        ("MaxRouterAdvertisementInterval", c_uint32), ("AdvertisingEnabled", c_uint8),
        ("ForwardingEnabled", c_uint8), ("WeakHostSend", c_uint8), ("WeakHostReceive", c_uint8),
        ("UseAutomaticMetric", c_uint8), ("UseNeighborUnreachabilityDetection", c_uint8),
        ("ManagedAddressConfigurationSupported", c_uint8),
        ("OtherStatefulConfigurationSupported", c_uint8), ("AdvertiseDefaultRoute", c_uint8),
        ("RouterDiscoveryBehavior", c_int32), ("DadTransmits", c_uint32),
        ("BaseReachableTime", c_uint32), ("RetransmitTime", c_uint32),
        ("PathMtuDiscoveryTimeout", c_uint32), ("LinkLocalAddressBehavior", c_int32),
        ("LinkLocalAddressTimeout", c_uint32), ("ZoneIndices", c_uint32 * 16),
        ("SitePrefixLength", c_uint32), ("Metric", c_uint32), ("NlMtu", c_uint32),
        ("Connected", c_uint8), ("SupportsWakeUpPatterns", c_uint8),
        ("SupportsNeighborDiscovery", c_uint8), ("SupportsRouterDiscovery", c_uint8),
        ("ReachableTime", c_uint32), ("TransmitOffload", c_uint8), ("ReceiveOffload", c_uint8),
        ("DisableDefaultRoutes", c_uint8),
    ]


class MIB_IPINTERFACE_TABLE(Structure):
    _fields_ = [("NumEntries", c_uint32), ("Table", MIB_IPINTERFACE_ROW * 1)]


class MIB_UNICASTIPADDRESS_ROW(Structure):
    _fields_ = [
        ("Address", SOCKADDR_INET), ("InterfaceLuid", c_uint64), ("InterfaceIndex", c_uint32),
        ("PrefixOrigin", c_int32), ("SuffixOrigin", c_int32), ("ValidLifetime", c_uint32),
        ("PreferredLifetime", c_uint32), ("OnLinkPrefixLength", c_uint8),
        ("SkipAsSource", c_uint8), ("DadState", c_int32), ("ScopeId", c_uint32),
        ("CreationTimeStamp", ctypes.c_int64),
    ]


class IP_ADAPTER_UNICAST_ADDRESS_LH(Structure):
    pass


IP_ADAPTER_UNICAST_ADDRESS_LH._fields_ = [
    ("Length", c_uint32), ("Flags", c_uint32),
    ("Next", POINTER(IP_ADAPTER_UNICAST_ADDRESS_LH)), ("Address", SOCKET_ADDRESS),
    ("PrefixOrigin", c_int32), ("SuffixOrigin", c_int32), ("DadState", c_int32),
    ("ValidLifetime", c_uint32), ("PreferredLifetime", c_uint32), ("LeaseLifetime", c_uint32),
    ("OnLinkPrefixLength", c_uint8),
]


class IP_ADAPTER_SIMPLE_ADDRESS(Structure):
    """Shared layout of the gateway, DNS server, anycast and multicast lists."""


IP_ADAPTER_SIMPLE_ADDRESS._fields_ = [
    ("Length", c_uint32), ("Reserved", c_uint32),
    ("Next", POINTER(IP_ADAPTER_SIMPLE_ADDRESS)), ("Address", SOCKET_ADDRESS),
]


class IP_ADAPTER_ADDRESSES_LH(Structure):
    pass


IP_ADAPTER_ADDRESSES_LH._fields_ = [
    ("Length", c_uint32), ("IfIndex", c_uint32), ("Next", POINTER(IP_ADAPTER_ADDRESSES_LH)),
    ("AdapterName", ctypes.c_char_p),
    ("FirstUnicastAddress", POINTER(IP_ADAPTER_UNICAST_ADDRESS_LH)),
    ("FirstAnycastAddress", c_void_p), ("FirstMulticastAddress", c_void_p),
    ("FirstDnsServerAddress", POINTER(IP_ADAPTER_SIMPLE_ADDRESS)),
    ("DnsSuffix", c_void_p), ("Description", c_void_p), ("FriendlyName", c_void_p),
    ("PhysicalAddress", c_uint8 * 8), ("PhysicalAddressLength", c_uint32), ("Flags", c_uint32),
    ("Mtu", c_uint32), ("IfType", c_uint32), ("OperStatus", c_int32),
    ("Ipv6IfIndex", c_uint32), ("ZoneIndices", c_uint32 * 16), ("FirstPrefix", c_void_p),
    ("TransmitLinkSpeed", c_uint64), ("ReceiveLinkSpeed", c_uint64),
    ("FirstWinsServerAddress", c_void_p),
    ("FirstGatewayAddress", POINTER(IP_ADAPTER_SIMPLE_ADDRESS)),
    ("Ipv4Metric", c_uint32), ("Ipv6Metric", c_uint32), ("Luid", c_uint64),
    ("Dhcpv4Server", SOCKET_ADDRESS), ("CompartmentId", c_uint32), ("NetworkGuid", GUID),
    ("ConnectionType", c_int32), ("TunnelType", c_int32), ("Dhcpv6Server", SOCKET_ADDRESS),
    ("Dhcpv6ClientDuid", c_uint8 * 130), ("Dhcpv6ClientDuidLength", c_uint32),
    ("Dhcpv6Iaid", c_uint32), ("FirstDnsSuffix", c_void_p),
]


class IP_OPTION_INFORMATION(Structure):
    _fields_ = [("Ttl", c_uint8), ("Tos", c_uint8), ("Flags", c_uint8),
                ("OptionsSize", c_uint8), ("OptionsData", c_void_p)]


# ICMP replies are parsed from raw bytes (see icmp.py): ICMP_ECHO_REPLY and
# ICMP_ECHO_REPLY32 share their first 16 bytes (Address, Status, RoundTripTime,
# DataSize, Reserved); ICMPV6_ECHO_REPLY is a packed 26-byte IPV6_ADDRESS_EX then
# Status at 28 and RoundTripTime at 32 (36 bytes).
ICMP_ECHO_REPLY_SIZE = 40 if ctypes.sizeof(c_void_p) == 8 else 28
ICMPV6_ECHO_REPLY_SIZE = 36
ICMPV6_STATUS_OFFSET = 28
ICMPV6_RTT_OFFSET = 32
IO_STATUS_BLOCK_SIZE = 2 * ctypes.sizeof(c_void_p)


class DOT11_SSID(Structure):
    _fields_ = [("uSSIDLength", c_uint32), ("ucSSID", c_uint8 * 32)]


class WLAN_INTERFACE_INFO(Structure):
    _fields_ = [("InterfaceGuid", GUID), ("strInterfaceDescription", c_uint16 * 256),
                ("isState", c_int32)]


class WLAN_INTERFACE_INFO_LIST(Structure):
    _fields_ = [("dwNumberOfItems", c_uint32), ("dwIndex", c_uint32),
                ("InterfaceInfo", WLAN_INTERFACE_INFO * 1)]


class WLAN_ASSOCIATION_ATTRIBUTES(Structure):
    _fields_ = [("dot11Ssid", DOT11_SSID), ("dot11BssType", c_int32),
                ("dot11Bssid", c_uint8 * 6), ("dot11PhyType", c_int32),
                ("uDot11PhyIndex", c_uint32), ("wlanSignalQuality", c_uint32),
                ("ulRxRate", c_uint32), ("ulTxRate", c_uint32)]


class WLAN_SECURITY_ATTRIBUTES(Structure):
    _fields_ = [("bSecurityEnabled", c_int32), ("bOneXEnabled", c_int32),
                ("dot11AuthAlgorithm", c_int32), ("dot11CipherAlgorithm", c_int32)]


class WLAN_CONNECTION_ATTRIBUTES(Structure):
    _fields_ = [("isState", c_int32), ("wlanConnectionMode", c_int32),
                ("strProfileName", c_uint16 * 256),
                ("wlanAssociationAttributes", WLAN_ASSOCIATION_ATTRIBUTES),
                ("wlanSecurityAttributes", WLAN_SECURITY_ATTRIBUTES)]


class WLAN_RATE_SET(Structure):
    _fields_ = [("uRateSetLength", c_uint32), ("usRateSet", c_uint16 * 126)]


class WLAN_REALTIME_CONNECTION_QUALITY_LINK_INFO(Structure):
    _fields_ = [("ucLinkID", c_uint8), ("ulChannelCenterFrequencyMhz", c_uint32),
                ("ulBandwidth", c_uint32), ("lRssi", c_int32), ("wlanRateSet", WLAN_RATE_SET)]


class WLAN_REALTIME_CONNECTION_QUALITY(Structure):
    _fields_ = [("dot11PhyType", c_int32), ("ulLinkQuality", c_uint32), ("ulRxRate", c_uint32),
                ("ulTxRate", c_uint32), ("bIsMLOConnection", c_int32), ("ulNumLinks", c_uint32),
                ("linksInfo", WLAN_REALTIME_CONNECTION_QUALITY_LINK_INFO * 1)]


def wstr(arr) -> str:
    """Decode a fixed UTF-16 array (c_uint16 * n) up to the first NUL."""
    raw = bytes(memoryview(arr).cast("B"))
    text = raw.decode("utf-16-le", errors="replace")
    end = text.find("\0")
    return text if end < 0 else text[:end]


def mac_str(arr, length: int) -> str:
    data = bytes(arr)[:max(0, min(length, len(arr)))]
    return ":".join("%02x" % b for b in data)
