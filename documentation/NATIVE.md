# app.native: Windows adapter, route and telemetry layer

`app/native/` is how VERA NOC reads Windows network state. It only reads, with
one exception: `icmp()` sends one echo request from an explicit source address.
It never scans for Wi-Fi networks and never changes adapters, routes, firewall,
location or privilege settings. It does not use credentials.

Imports work on every platform. Off Windows, `discover()` raises
`NativeUnavailable` and every other call returns an error result.

## Public API (`from app import native`)

| Call | Returns | Failure behaviour |
|---|---|---|
| `discover(*, backend=None)` | `list[Adapter]`: physical Ethernet and Wi-Fi adapters, including down or disabled ones that Windows still lists | Raises `NativeError` (an `OSError` subclass; `.code` holds the Win32 error, `.permission` is true for access denied) if the interface table cannot be read. A failure is never returned as an empty list. |
| `route(adapter, destination, source, *, backend=None)` | dict with `ok, index, source, next_hop, reason, destination, family, on_link, prefix, metric, …` | Never raises. Returns `ok: False` with a reason. |
| `icmp(adapter, destination, timeout=0.8, *, source=None, backend=None)` | `app.model.Result` | Never raises. Never `VERIFIED`. |
| `counters(adapter, *, backend=None)` | `rx/tx_bytes, rx/tx_packets, rx/tx_errors, rx/tx_discards, speed_mbps, duplex` (only when offered), `read_ms, mono_ms, …` | Never raises. On failure returns `{"error": …}`. |
| `wireless(adapter, *, backend=None)` | `state, ssid, bssid, quality, rssi_dbm, channel, rx_mbps, tx_mbps, phy_type, auth, cipher, link_quality, links, …` | Never raises. On failure returns `{"error": …}`. A disconnected interface is reported as a state, not an error. |
| `events(since_ms, *, backend=None, limit=200)` | `list[dict]` of `{timestamp_ms, provider, event_id, category, channel, record_id, level, data}`, oldest first | Never raises. A channel that cannot be read produces a `source_error` entry. |
| `ChangeMonitor(backend=None)` | `.start()`, `.wait(timeout) -> bool`, `.generation`, `.kinds`, `.close()`, context manager | `start()` raises `NativeError` if Windows refuses the registration. |
| `available()` | `True` when the Windows backend loaded | none |

In tests, every call takes an optional `backend=`. A test can also replace the
process-wide backend with `app.native.set_backend(fake)`.

## Discovery

**What counts as a physical adapter.** An adapter is reported only if all of
these hold in its `MIB_IF_ROW2.InterfaceAndOperStatusFlags`:

- `HardwareInterface` and `ConnectorPresent` are set.
- `FilterInterface` and `EndPointInterface` are clear.

Its interface type must also be Ethernet (6) or IEEE 802.11 (71).

The physical medium then picks the path:

- `NdisPhysicalMedium802_3` → **Ethernet**.
- `NdisPhysicalMediumNative802_11` or `NdisPhysicalMediumWirelessLan` → **Wi-Fi**.

As a second guard only, a description containing words such as "Virtual",
"Hyper-V", "VirtualBox", "TAP-", "WireGuard", "Bluetooth" or "Wi-Fi Direct" is
excluded.

On the development host (Windows 11 build 26300) this gives exactly one adapter:
the Realtek PCIe NIC. It excludes:

- the VirtualBox host-only adapter (not hardware, no connector, endpoint flag set, even though its medium is 802.3);
- the WSL vEthernet adapter and the Hyper-V switch extension;
- Bluetooth PAN;
- the WAN miniports;
- the kernel debug adapter;
- 19 filter interfaces.

The flags agree with `Get-NetAdapter` (`HardwareInterface`, `ConnectorPresent`, `EndpointInterface`).

**Sources read on each call** (warm cost about 2.5 ms):

- `GetIfTable2Ex(MibIfTableNormalWithoutStatistics)`
- `GetAdaptersAddresses` (gateways included; anycast and multicast skipped)
- `GetIpForwardTable2`, reduced to default and split-default routes (`/0`, `/1`)
- `GetIpInterfaceTable`
- for each Wi-Fi adapter: `WlanEnumInterfaces` and `WlanQueryInterface(current_connection)`

**State.** Discovery never reports `VERIFIED`. The first matching rule wins:

| State | When |
|---|---|
| `ADAPTER_DISABLED` | Admin status is down, or the interface is not present. |
| `DISCONNECTED` | The interface is not up or media is disconnected, or WLAN reports any state other than connected. |
| `NO_ADDRESS` | There is no usable address, or TCP/IP is not bound (`details.ip_bound` is `False`). Usable means DAD state preferred or deprecated; tentative and duplicate addresses are not usable. |
| `SELF_ASSIGNED_ADDRESS` | The only IPv4 address is in 169.254/16. |
| `NO_GATEWAY` | The primary family has no default gateway. |
| `INSUFFICIENT_PERMISSIONS` | Wi-Fi only: Windows withheld SSID/BSSID because location access is off. |
| `UNVERIFIED` | 802.1X is not authenticated, or there is an address conflict: DAD marked an address duplicate, or two adapters hold the same IPv4 address. |
| `PARTIALLY_VERIFIED` | None of the above. |

`WRONG_NETWORK` and `VPN_INTERFERENCE` are policy decisions for the caller. Use
`details.ssid`, `details.vpn_active` and `details.gateways` to make them.

**Primary address.** The primary address is the first usable IPv4 address.
Without one, it is the first preferred global IPv6 address, sorted stable before
temporary.

**`details` keys:**

| Group | Keys |
|---|---|
| Identity | `luid`, `mac`, `if_type`, `physical_medium`, `oper_status`, `admin_status`, `media_connect`, `hardware`, `connector_present`, `not_authenticated`, `paused`, `low_power`, `ip_bound` |
| IPv4 | `ipv4`, `ipv4_prefix` |
| IPv6 | `ipv6` (preferred addresses only, so every entry is a valid source for new connections), `ipv6_prefix`, `ipv6_temporary`, `ipv6_deprecated`, `ipv6_link_local` |
| Address problems | `self_assigned`, `address_conflict`, `address_pending` |
| Gateways | `gateway6`, `gateways` |
| Duplicate networks | `shared_subnet_with` (indexes of other physical adapters on the same IPv4 subnet). Each adapter still keeps its own address and gateway. |
| VPN | `vpn_active`, `vpn_routes`, `virtual_default_route`, `virtual_routes`. `vpn_active` means a non-physical interface that is up holds a default or split-default route and looks like a tunnel: PPP, tunnel or proprietary-virtual interface type, a tunnel type set, or a VPN product name. A Hyper-V or other virtual switch holding the default route sets `virtual_default_route` instead. |
| Host model | `weak_host_send_interfaces`, `forwarding4`, `forwarding6`, `connected4`, `connected6` |
| Configuration | `dhcp`, `dhcp_server`, `dns_suffix`, `ipv4_enabled`, `ipv6_enabled`, `metric4`, `metric6`, `mtu`, `rx_mbps`, `tx_mbps` |
| Wi-Fi | `ssid`, `bssid`, `profile`, `wlan_state`, `wlan_error`, `wlan_error_code` |
| Partial failures | `errors` |

Values that change every second, such as RSSI and rates, are left out of
discovery so that `Adapter` equality does not churn. `speed_mbps` does follow Wi-Fi
rate changes.

## route(): GetBestRoute2 with no fallback

`GetBestRoute2` treats the source address as a **preference**, not a filter.
On the development host, a lookup for the VirtualBox interface index with the
Ethernet adapter's source address returned the Ethernet route.

`ok` is therefore `True` only when every check below passes:

1. The destination and source are valid literals of the same family. A `%scope`
   suffix, if given, must equal `adapter.index`. Loopback, multicast,
   unspecified and limited-broadcast destinations are rejected. A 169.254 or
   fe80 source is accepted only for a link-local destination.
2. `GetIpInterfaceEntry(index, family)` exists and reports `Connected`.
3. `GetUnicastIpAddressEntry(source, index)` shows the source is on that
   interface **now**, in DAD state preferred or deprecated. A deprecated source
   is accepted and flagged as `source_deprecated`.
4. `GetBestRoute2(NULL, index, &source, &destination)` succeeds.
5. The returned route has the **same** interface index, the returned best source
   is the **same** address, and the route is not a loopback route.
6. No connected interface of that family has `WeakHostSend` set (the result is
   cached for 2 s). Strong-host send is what ties a source address to its
   interface. `ForwardingEnabled` is reported but not judged, because Microsoft
   does not document how it interacts with send behaviour.

**Reasons when `ok` is `False`:**

- `no_route`: the interface has no path to the destination. This is the only
  reason that means the network itself has no path.
- `no_interface`, `interface_not_found`, `interface_disconnected`
- `invalid_destination`, `loopback_destination`, `invalid_source`,
  `family_mismatch`, `scope_mismatch`, `self_assigned_source`, `source_scope`
- `source_not_on_interface`, `source_conflict`, `source_not_ready`
- `interface_mismatch`: `index` is set to the route's own index.
- `source_mismatch`: `source` is set to Windows' best source.
- `loopback_route`, `weak_host_send`, `permission_denied`, `api_error`
- `native_unavailable`, `internal_error`

`next_hop` is `""` for an on-link route. A call costs 0.1–0.2 ms.

## icmp()

1. Pick a source on the adapter. For IPv4, the first usable IPv4 address. For a
   link-local IPv6 destination, the IPv6 link-local address. For any other IPv6
   destination, the first preferred stable address. `source=` overrides the
   choice but is still checked.
2. Check `route()`. If it fails, **nothing is sent**:

   | Route reason | Outcome |
   |---|---|
   | `no_route` | `NETWORK_UNREACHABLE` |
   | interface down or source stale | `INTERFACE_UNAVAILABLE` |
   | 169.254 source | `SELF_ASSIGNED_ADDRESS` |
   | access denied | `PERMISSION_DENIED` |
   | anything else | `PROBE_ERROR` |

3. Send exactly one request with `IcmpSendEcho2Ex` (IPv4) or `Icmp6SendEcho2`
   (IPv6). The source address is passed explicitly. The payload is 32 bytes; the
   timeout is rounded up to whole milliseconds.
4. Check `route()` again. If it no longer matches the first answer, the result is
   `PROBE_ERROR`, with the observed outcome kept in `details.observed_outcome`.

**Outcome mapping:**

| Echo result | Outcome |
|---|---|
| Reply from the destination | `SUCCESS` |
| Reply from the destination, measured time over the timeout | `LATE_RESPONSE` |
| Reply from another address | `UNEXPECTED_RESPONSE` |
| `IP_REQ_TIMED_OUT` | `TIMEOUT` |
| `IP_DEST_NET_UNREACHABLE`, `IP_BAD_ROUTE` | `NETWORK_UNREACHABLE` |
| `IP_DEST_HOST_UNREACHABLE` | `HOST_UNREACHABLE` |
| TTL exceeded, parameter problem, port or protocol unreachable | `UNEXPECTED_RESPONSE` |
| Anything else | `PROBE_ERROR` |

`verification` is `PARTIALLY_VERIFIED` for the attributable outcomes above and
`UNVERIFIED` otherwise. It is never `VERIFIED`: the ICMP API cannot show which
interface carried the packet.

`latency_ms` is the monotonic (`perf_counter`) time taken by the echo call, set
for `SUCCESS` and `LATE_RESPONSE` only. `details.rtt_reported_ms` holds the
kernel's whole-millisecond RTT.

Other `details` keys: `route`, `route_after`, `source`, `index`, `family`,
`sent`, `replies`, `reply_address`, `icmp_status`, `icmp_status_name`,
`payload_echoed`, `elapsed_ms`, `timeout_ms`.

Replies are read from raw bytes. For IPv4, `Address`, `Status`,
`RoundTripTime` and `DataSize` sit at the same offsets in `ICMP_ECHO_REPLY` and
`ICMP_ECHO_REPLY32`, so either layout parses. For IPv6, the address sits at
bytes 6..22 of the packed `IPV6_ADDRESS_EX`, `Status` at byte 28 and `RoundTripTime`
at byte 32.

## counters()

- **Statistics:** `GetIfEntry2Ex(MibIfEntryNormal)`. `rx_packets` is unicast
  plus non-unicast.
- **Index reuse:** if the index now belongs to a different GUID, for example
  after hot-plug, the call returns `error: identity_changed`.
- **Duplex:** `OID_GEN_LINK_STATE`, read with `IOCTL_NDIS_QUERY_GLOBAL_STATS` on
  `\\.\{GUID}` opened with zero access rights. This works without admin on this
  host and agrees with `Get-NetAdapter`. `duplex` is present only for `full` or
  `half`; otherwise `duplex_unavailable` holds the error code.
- **Rate calculation:** `read_ms` (UTC) and `mono_ms` (monotonic) are included.

## wireless()

The connection state comes from `WlanEnumInterfaces`. Everything else comes from
`WlanQueryInterface`:

| Values | Opcode |
|---|---|
| `ssid`, `bssid`, `profile`, `phy_type`, `quality` (0–100), rates, `auth`, `cipher` | `current_connection` |
| `channel` | `channel_number` (ULONG) |
| `rssi_dbm` | `rssi` (LONG) |
| `link_quality`, and per-link `rssi_dbm` in `links` | `realtime_connection_quality` |

Rules:

- **No scanning.** It never calls `WlanScan` or reads the BSS list. Nothing is
  derived: RSSI never from quality, channel never from frequency.
- **Rate units.** Microsoft does not document the unit of
  `WLAN_ASSOCIATION_ATTRIBUTES.ulRxRate`. `rx_rate_kbps` is the raw value and
  `rx_mbps = raw / 1000`, matching what `netsh` shows.
- **Realtime link values.** Microsoft's documentation of the frequency and
  bandwidth units is inconsistent, so those stay raw (`center_frequency_raw`,
  `bandwidth_raw`).
- **Location consent (Windows 11).** Without location consent, the
  `current_connection` query returns `ERROR_ACCESS_DENIED`. That becomes
  `error: permission_denied`, `permission: location` and a `hint`, while
  `rssi_dbm` and `channel`, which are not location-gated, are still filled.
  Before the query, the module reads the consent store in the registry
  (read-only). If it reads `Deny`, the call is skipped so Windows shows no
  prompt. If it reads `unknown`, the first query may trigger Windows' one-time
  consent prompt for the app.
- **Errors:** `wlan_service_unavailable` (WLAN AutoConfig is not running; this is
  the case on this host, which has no Wi-Fi), `not_a_wlan_interface`,
  `not_wifi`, `wlan_error` (with `code`).

## events()

One structured `EvtQuery` per channel. For windows of 6 hours or less, a single
time-only pass is filtered in Python; longer or busy windows use one `Select`
per provider. A single combined XPath is rejected by the event log service as
too complex (error 15001).

- **Order:** oldest first; `source_error` entries come first.
- **Limits:** lookback is capped at 7 days; `limit` defaults to 200. When a cap
  is hit, a `truncated` source error is added and the newest events are kept.
- **Cost:** about 28 ms for a 1-minute window and about 70 ms for 7 days.
- **Deduplication:** `since_ms` is inclusive, so remove repeats with
  `(channel, record_id)`.

**What is copied.** Only allow-listed numbers, booleans, GUIDs and timestamps
are kept. Never copied: message text, SSIDs, profile names, MAC or hardware
addresses, identities and user names, process names, device instance IDs,
computer names and NIC descriptions.

| Category | Source (provider/id) | data |
|---|---|---|
| `sleep` | Kernel-Power 42; 506 (Modern Standby) | target/effective state, reason |
| `resume` | Kernel-Power 107; 507 (Modern Standby: `disconnected_standby`, `duration_us`); Power-Troubleshooter 1 (`sleep_ms`, `wake_ms`, `wake_source_type`) | |
| `standby_connectivity`, `power_source`, `shutdown`, `boot`, `unexpected_restart` | Kernel-Power 172, 105, 109; Kernel-General 12, 13; Kernel-Power 41 | |
| `clock` | Kernel-General 1 (`new_ms`, `old_ms`, `delta_ms`, `reason`); Time-Service/Operational 261 | |
| `clock_sync`, `clock_sync_error`, `timezone` | Time-Service 35/37, 129/134; Kernel-General 24 | |
| `driver_reset` | NDIS 10400 (`interface_guid`, `index`, `reset_reason`, `reset_count`) | |
| `driver_event` | NDIS 10317 | `miniport_event` |
| `address_conflict` | Tcpip 4199 (`address` only) | |
| `port_exhaustion`, `endpoint_reuse` | Tcpip 4231 (TCP), 4266 (UDP), 4227 | |
| `wlan_connecting`, `wlan_connected`, `wlan_connect_failed`, `wlan_disconnected` | WLAN-AutoConfig/Operational 8000–8003 | `interface_guid`, `connection_id`, `reason_code`, `rssi_dbm`, `phy_type`, `auth`, `cipher` |
| `wlan_association_started`, `wlan_associated`, `wlan_association_failed`, `wlan_roam` | 11000–11002 | `reason_code`, `dot11_status` |
| `wlan_auth_started`, `wlan_auth_succeeded`, `wlan_auth_failed`, `wlan_security_stopped`, `wlan_8021x_*` | 11010, 11005, 11006, 11004, 12011–12014 | reason and error codes only |
| `wlan_service`, `wlan_recovery` | WLAN-AutoConfig (System) 4000/4001, 4003 | |
| `dhcp_lease_lost`, `dhcp_no_address`, `dhcp_nack`, `dhcp_renew_failed`, `dhcp_address_conflict`, `dhcp_autoconfig_failed`, `ra_flags_changed` | Dhcp-Client/Admin, Dhcpv6-Client/Admin | `family`, `status_code` |
| `network_connected`, `network_disconnected`, `network_state_change` | NetworkProfile/Operational 10000/10001/4004 | numeric type, state and category; no names |
| `link_up`, `link_down` | Wired-AutoConfig/Operational 15501/15500 (only while the Wired AutoConfig service runs) | |
| `hotplug`, `dock` | Kernel-PnP/Configuration 400/410/420. Only the Net device class, or an ACPI `PNP0C15` docking station, is kept. | `action`, `bus`, `status`, `problem` |

**Roaming.** `wlan_roam` is an association success (11001) on a WLAN
`ConnectionId` that already connected (8001) and has not disconnected since,
within the same query window. `data.evidence` is
`reassociation_same_connection`. For a direct live check, compare
`wireless()["bssid"]` over time.

**Source errors** come first in the list: `{"category": "source_error",
"provider": "VeraNOC.native", "data": {"error":
"permission_denied" | "channel_not_found" | "query_error" | "truncated" |
"native_unavailable", "code": …}}`.

Channels on this host are readable by interactive users. The NDIS and DHCP
Operational channels are disabled by default and are not enabled, because
changing Windows settings is out of scope.

## ChangeMonitor (hot-plug)

`NotifyIpInterfaceChange`, `NotifyUnicastIpAddressChange` and
`NotifyRouteChange2` are registered for AF_UNSPEC. The callbacks only bump
`generation` and set an event. `wait(timeout)` returns `True` once a change has
arrived, which lets the scheduler run `discover()` immediately on plug, unplug,
DHCP or link changes instead of polling faster. `close()` cancels the
registrations; it must not be called from inside a callback.

## Gateway identity (read-only neighbor cache)

`discover()` adds three keys to every adapter's `details`:

| Key | Value |
|---|---|
| `gateway_identity` | 64-character hex string, or `None` |
| `gateway_identity_status` | why it is `None`, or `ok` |
| `gateway_neighbor_state` | Windows' neighbor state for the gateway entry (`reachable`, `stale`, `delay`, `probe`, `permanent`, `incomplete`, `unreachable`), or `None` when no entry was read |

**What is read.** `GetIpNetEntry2` is called once, for exactly
(`adapter.index`, `adapter.gateway`). Microsoft documents it as retrieving an
existing neighbor entry; resolving is `ResolveIpNetEntry2`, which "flushes any
existing neighbor entry … and then resolves … by sending ARP requests". That
function, `SendARP` and table scans are never called. On the development host a
lookup of an address with no entry returned "not found" and left no entry
behind (checked with `Get-NetNeighbor`).

**Validation before reading.** All of these must hold, otherwise nothing is read:

- the adapter is up;
- its primary gateway is IPv4 and inside RFC 1918 (10/8, 172.16/12, 192.168/16);
- the gateway is on one of the adapter's own IPv4 subnets.

**Validation of the entry.**

- The returned index and address equal the ones asked for.
- The state is probe, delay, stale, reachable or permanent, and the
  `IsUnreachable` flag is clear.
- The hardware address is exactly 6 bytes, not all zeros, not broadcast and not
  multicast.

`stale` is accepted: Windows keeps the last confirmed address and does not check
it again until traffic is sent. The state is reported so policy can weigh it.

**The value.** `HMAC-SHA256(key, "VERA-NOC gateway-identity v1|" + gateway IPv4
(4 bytes) + MAC (6 bytes))`, as hex.

- The key is SHA-256 of this Windows installation's `MachineGuid` (read-only
  registry read), so equal values mean the same gateway IP and the same hardware
  address on this machine.
- A plain SHA-256 of a MAC could be reversed by trying every address in a
  vendor's range; the machine key prevents that outside this machine.
- Values do not carry over to another PC or a reinstall; the operator re-confirms
  the site there.
- The raw MAC is never returned, logged or kept: `NeighborEntry.physical` is
  hidden from `repr`.

**Statuses:**

| Status | Meaning |
|---|---|
| `ok` | identity computed |
| `no_ipv4_gateway` | no IPv4 default gateway on this adapter |
| `interface_down` | adapter not up |
| `gateway_not_private` | gateway outside RFC 1918 |
| `gateway_not_on_link` | gateway not on the adapter's own subnet |
| `not_in_cache` | Windows has no entry for this gateway yet |
| `neighbor_unresolved` | entry exists but resolution is still in progress |
| `neighbor_unreachable` | entry marked unreachable |
| `neighbor_mismatch` | Windows returned an entry for a different index or address |
| `not_ethernet_address` | hardware address is not 6 bytes |
| `invalid_address` | all zeros, broadcast or multicast |
| `interface_not_found` | the index no longer exists |
| `permission_denied` | Windows refused the read |
| `key_unavailable` | machine key could not be read |
| `api_error` | any other API failure |
| `native_unavailable` | not on Windows |

`not_in_cache` is normal right after boot or a link change, until something has
talked to the gateway; this module never makes that traffic.

**Cost and churn.** About 17 µs per adapter per discovery. `Adapter.identity` is
unchanged, but `Adapter` equality changes when the status changes, for example
when an entry ages out of the cache.

**ABI.** `MIB_IPNET_ROW2` is 88 bytes on x64. Field offsets: `InterfaceIndex` 28,
`InterfaceLuid` 32, `PhysicalAddress` 40, `PhysicalAddressLength` 72, `State` 76,
`Flags` 80, `ReachabilityTime` 84. These were measured with MSVC 14.44 against SDK
10.0.26100 and are pinned in `tests/test_native_gateway.py`. The call is
`DWORD GetIpNetEntry2(PMIB_IPNET_ROW2)`, with `Address` and `InterfaceIndex`
set on input. `ERROR_NOT_FOUND` means there is no entry.

## How this was checked (2026-12-21, Windows 11 Pro 10.0.26300, Python 3.12.10 x64)

- **Struct layouts.** All struct layouts were compared with `sizeof` and
  `offsetof` from MSVC 14.44 compiled against Windows SDK 10.0.26100 headers. The
  probe ran in a temporary directory that was then deleted. 22 sizes and 51
  offsets are pinned in `tests/test_native_structs.py`.
- **Live passive reads.** Interfaces, addresses, DAD states, metrics, MTUs,
  default routes, constrained route lookups, link state and duplex were read
  live and agree with `Get-NetAdapter`, `Get-NetIPAddress`, `Get-NetIPInterface`,
  `Get-NetRoute` and `Find-NetRoute`. No packets were sent.
- **Event IDs and fields.** Taken from the provider metadata installed on this
  host (`Get-WinEvent -ListProvider`).
- **Tests.** Run with
  `python -m pytest tests/test_native.py tests/test_native_structs.py tests/test_native_telemetry.py`
  (offline and deterministic, with a scripted backend). The live smoke tests
  only read local state and skip off Windows.

## Known limits

- **ICMP on the wire:** not exercised here; the lead runs it. The reply parsing
  is unit-tested against both 64-bit and 32-bit reply layouts.
- **Wi-Fi:** this host has no Wi-Fi adapter and the WLAN AutoConfig service is
  stopped. The WLAN code is therefore checked only through MSVC-verified layouts
  and fakes. The 11001 reassociation rule is inferred from event metadata, not
  observed.
- **Hyper-V external virtual switch:** when the host's IP lives on a
  `vEthernet` adapter bound to the NIC, the physical adapter is reported with
  `NO_ADDRESS` (`ip_bound` false). That mode is not followed.
- **NIC driver events:** driver-specific providers (vendor link up/down events)
  are not read; their names differ per vendor. NDIS 10400 covers resets for any
  driver.
- **Duplex query:** uses the legacy `IOCTL_NDIS_QUERY_GLOBAL_STATS`, which
  Microsoft marks for possible deprecation. If Windows refuses it,
  `duplex_unavailable` carries the error code.
- **Clock events:** Kernel-General 1 also fires for 0 ms adjustments, so use
  `delta_ms` to filter.

## Sources

Microsoft Learn pages, read 2026-12-21:

- GetBestRoute2: https://learn.microsoft.com/en-us/windows/win32/api/netioapi/nf-netioapi-getbestroute2
- IcmpSendEcho2Ex: https://learn.microsoft.com/en-us/windows/win32/api/icmpapi/nf-icmpapi-icmpsendecho2ex
- WLAN_INTF_OPCODE: https://learn.microsoft.com/en-us/windows/win32/api/wlanapi/ne-wlanapi-wlan_intf_opcode
- WLAN_ASSOCIATION_ATTRIBUTES: https://learn.microsoft.com/en-us/windows/win32/api/wlanapi/ns-wlanapi-wlan_association_attributes
- WLAN_REALTIME_CONNECTION_QUALITY: https://learn.microsoft.com/en-us/windows/win32/api/wlanapi/ns-wlanapi-wlan_realtime_connection_quality
- WLAN_REALTIME_CONNECTION_QUALITY_LINK_INFO: https://learn.microsoft.com/en-us/windows/win32/api/wlanapi/ns-wlanapi-wlan_realtime_connection_quality_link_info
- Changes to API behavior for Wi-Fi access and location: https://learn.microsoft.com/en-us/windows/win32/nativewifi/wi-fi-access-location-changes
- GetIpNetEntry2 (page updated 2024-02-22): https://learn.microsoft.com/en-us/windows/win32/api/netioapi/nf-netioapi-getipnetentry2
- MIB_IPNET_ROW2 (page updated 2025-11-25): https://learn.microsoft.com/en-us/windows/win32/api/netioapi/ns-netioapi-mib_ipnet_row2
- NL_NEIGHBOR_STATE (page updated 2024-02-22): https://learn.microsoft.com/en-us/windows/win32/api/nldef/ne-nldef-nl_neighbor_state
- ResolveIpNetEntry2 (page updated 2024-02-22, read only to confirm it is the call that sends): https://learn.microsoft.com/en-us/windows/win32/api/netioapi/nf-netioapi-resolveipnetentry2
- MIB_IPINTERFACE_ROW (strong and weak host model): https://learn.microsoft.com/en-us/windows/win32/api/netioapi/ns-netioapi-mib_ipinterface_row (seen through search summaries only)

Local primary sources:

- Windows SDK 10.0.26100 headers: `netioapi.h`, `IPTypes.h`, `IPExport.h`,
  `IcmpAPI.h`, `wlanapi.h`, `wlantypes.h`, `windot11.h`, `ntddndis.h`, `ifdef.h`
- Event provider metadata on this host

For these APIs the headers were used rather than reading their Learn pages:
`GetAdaptersAddresses`, `MIB_IF_ROW2`/`GetIfTable2Ex`, `EvtQuery`,
`NotifyIpInterfaceChange` and `OID_GEN_LINK_STATE`.
