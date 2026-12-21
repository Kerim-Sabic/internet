# Probes (`app/probes/`)

Interface-bound network probes for VERA NOC on Windows. Every function returns
`app.model.Result` and never raises. All timeouts are float seconds; latencies
are monotonic milliseconds.

| Function | Sample.kind | What it measures |
|---|---|---|
| `tcp(adapter, destination, port=443, timeout=1.4)` | `tcp` | One TCP connect to a numeric public Internet address |
| `dns(adapter, server, domain, qtype="A", timeout=1.8)` | `dns` | One direct DNS query (A/AAAA) to a resolver literal, UDP with TCP fallback |
| `https(adapter, server, url, expected=204, body=None, timeout=5.0)` | `https` | Direct DNS via `server`, TCP 443, TLS, one GET |
| `system_dns(domain, timeout=2.0, *, qtype="A")` | `system_dns` | The Windows DNS Client (cache, hosts, configured servers), path `System` |

Package layout: `_core.py` (adapter checks, binding, route evidence, results),
`_policy.py` (which addresses may be contacted), `_tcp.py`, `_dnswire.py`
(DNS encode/decode), `_dns.py`, `_https.py`, `_sysdns.py` (DnsQueryEx).

## How an adapter-bound probe runs

1. **Adapter check.** `path` must be Ethernet or Wi-Fi, `index` > 0, `up` true
   and `state` one of VERIFIED, PARTIALLY_VERIFIED, UNVERIFIED, NO_GATEWAY,
   WRONG_NETWORK, VPN_INTERFERENCE. Otherwise no packet is sent:
   SELF_ASSIGNED_ADDRESS → `SELF_ASSIGNED_ADDRESS`, INSUFFICIENT_PERMISSIONS →
   `PERMISSION_DENIED`, anything else → `INTERFACE_UNAVAILABLE`.
2. **Source.** IPv4 uses `adapter.address` (169.254.x.x → `SELF_ASSIGNED_ADDRESS`).
   IPv6 picks from `adapter.details["ipv6"]`: a global address for public
   destinations, a ULA for a ULA resolver, a link-local one (scope = adapter
   index) for a link-local resolver.
3. **Route before.** `app.native.route(adapter, destination, source)` (lazy
   import). It must return `ok=True`, `index == adapter.index` and
   `source == source`. `reason` starting `no_route` → `NETWORK_UNREACHABLE`,
   PARTIALLY_VERIFIED, nothing sent. Adapter-shaped reasons
   (`interface_disconnected`, `source_not_on_interface`, `source_not_ready`,
   `source_conflict` → `INTERFACE_UNAVAILABLE`; `self_assigned_source`;
   `permission_denied`) map to those outcomes; every other failure, a missing
   `app.native` or an exception → `PROBE_ERROR`. Never an outage.
4. **Binding.** `IP_UNICAST_IF` (IPPROTO_IP, 31) with the index in **network**
   byte order, or `IPV6_UNICAST_IF` (IPPROTO_IPV6, 31) in **host** byte order,
   then `getsockopt` must read the same index back (Windows returns both in host
   byte order), then `bind((source, 0))`. Rejected or unreadable option or a
   different read-back → fail closed before connect.
5. **Effective source.** `getsockname()` after connect (and before any UDP
   datagram) must equal the source. On a failed connect it is still read, so a
   TIMEOUT can be VERIFIED.
6. **Route after.** Same lookup again; `ok`, index, source and `next_hop` must
   be unchanged.

**VERIFIED** only when 3 to 6 all hold. If packets left but any evidence is
missing or changed, the result becomes `PROBE_ERROR`, UNVERIFIED, with
`details["observed_outcome"]` keeping what was seen. Fail closed means
unknown: never a success and never an outage. `PROBE_ERROR` is always
UNVERIFIED. Results where only local route evidence exists and nothing was sent
are PARTIALLY_VERIFIED.

The whole probe shares one deadline: route checks, connect, every receive and
any TCP fallback, TLS read and write only get the time that is left.

## What may be contacted (`_policy.py`)

- `tcp` destination: an IP literal (no host names, no `%zone`) that is public
  unicast. Refused: private, loopback, link-local, CGNAT 100.64/10, multicast,
  broadcast, reserved, documentation and benchmark ranges, IPv4-mapped IPv6,
  6to4/Teredo, NAT64 with a non-public embedded IPv4, the adapter's own subnet,
  its address and gateways. A refused target is `PROBE_ERROR`
  (`reason: unsafe_destination`, `policy: <why>`), no socket opened.
- `dns` server: an IP literal. Public resolvers are allowed. A non-public one is
  allowed only when it is in that adapter's `adapter.dns` (router DNS), so one
  adapter's router is never queried through the other. Loopback, unspecified,
  multicast, broadcast and mapped addresses are always refused. A `%zone` is
  accepted only on a link-local address and only if it equals the adapter index.
- `https` URL: `https` scheme, port absent or 443, no user or password, a
  public-looking DNS name (no IP literal, single label, `.local`, `.lan`,
  `.internal`, `.home.arpa`, `localhost` and similar).

**DNS rebinding guard.** `https` resolves the host once, over the same adapter,
with the given resolver. Only an answer that passes the `tcp` destination policy
is used, and the TCP connection goes to exactly that address on port 443. No
second lookup, no system resolver and no adapter fallback. If every answer is
private, the result is `UNEXPECTED_RESPONSE` (`reason: unsafe_dns_answer`,
`rejected_answers` lists why) and no TCP connection is made. A captive portal or
a hijacking resolver shows up this way.

## DNS (`_dns.py`, `_dnswire.py`)

- Query: random 16-bit ID, RD set, one question, no EDNS. One UDP datagram, no
  retransmission, so a lost packet is a real `TIMEOUT`. A truncated (TC) reply is
  repeated over TCP with a new ID, the same binding checks and the remaining time.
- A reply is accepted only with the right ID, QR=1, opcode 0 and an exact echo of
  the question (name case-insensitively, type, class IN). Datagrams that do not
  match are ignored and the probe keeps waiting (`ignored_datagrams`). Error
  rcodes without a question section are accepted (`question_echoed: false`).
- Name decompression: every pointer must jump strictly before the segment it
  leaves (so decoding ends), names are at most 255 octets, labels at most 63,
  label types 0x40 and 0x80 are rejected, and every length is bounds-checked.
- Answers: CNAMEs are followed from the query name (at most 8). Only A/AAAA
  records owned by that chain count; others are ignored and counted
  (`ignored_records`). A records must be 4 bytes and AAAA 16. TTL is the minimum
  over the accepted records and CNAMEs, and a TTL with the high bit set counts
  as 0.
- Outcomes: answers → `SUCCESS`; NXDOMAIN, SERVFAIL, REFUSED, FORMERR, NOTIMP
  and NOERROR without data (`nodata`) → `DNS_FAILURE` with `reason`; a malformed
  reply, a TC reply over TCP or an early close → `UNEXPECTED_RESPONSE`; ICMP port
  unreachable → `CONNECTION_REFUSED`.

Details: `rcode`, `answers` (up to 16), `ttl`, `qtype`, `domain`, `server`,
`tcp_fallback`, `udp_ms` (if fallback), `cnames`.

## HTTPS (`_https.py`)

Stages: `dns_ms` → `tcp_ms` → `tls_ms` → `ttfb_ms` (from request sent to the
first response byte). `latency_ms` is the time from the start of DNS to the
response head. The TLS context is the standard one (`check_hostname`,
CERT_REQUIRED, at least TLS 1.2, SNI = host, ALPN http/1.1). It uses the Windows
ROOT/CA stores plus the `certifi` bundle when installed. A context without
verification is refused before any packet is sent. TLS runs through MemoryBIOs,
so every read and write keeps to the deadline.

Request: `GET <path> HTTP/1.1`, `Host`, `Connection: close`,
`Accept-Encoding: identity`, no cookies, no credentials. Response: 1xx interim
heads are skipped; the head is limited to 16 KiB. The body is read only when
`body` is given, and then at most `len(body)+1` bytes (Content-Length, chunked
or until close). Redirects are never followed: a 3xx that was not expected →
`UNEXPECTED_RESPONSE` with `reason: redirect_not_followed` and only
`location_host` (never the full Location, which can carry MAC addresses or tokens).

Outcomes: DNS problems (including a resolver timeout, `dns_outcome` kept) →
`DNS_FAILURE`; connect errors as for `tcp`; certificate or handshake failure or
EOF → `TLS_FAILURE` (`verify_message`, `verify_code`); wrong status or body, or
a malformed head → `UNEXPECTED_RESPONSE`; deadline → `TIMEOUT` (`stage` names
where). `certificate`: `subject_cn`, `issuer_cn`, `issuer_o`, `san_count`,
`not_before_ms`, `not_after_ms`, `days_left`, `sha256` (DER), `tls_version`,
`cipher`, `alpn`.

## System DNS (`_sysdns.py`)

`DnsQueryEx` (Windows 8+) run asynchronously. Completion comes on a Windows
thread-pool callback. On timeout the probe calls `DnsCancelQuery`, waits up to
0.5 s for the callback, and returns `TIMEOUT`. **No Python thread is created**,
and native structures stay referenced until Windows has called back, so a
cancelled query can never write into freed memory. At most 4 lookups may be
outstanding (including ones abandoned after a timeout). Beyond that the result
is `PROBE_ERROR` `resolver_busy` immediately, never a queue. Records are freed
with `DnsFree(..., DnsFreeRecordList)`. At interpreter exit, pending queries are
cancelled.

Status mapping: 0 → `SUCCESS` (or `nodata`), 9003/11001 → NXDOMAIN, 9501/11004 →
nodata, 9002/11002 → SERVFAIL, 9005 → REFUSED, 9852 → `no_dns_servers`, 1460/9705
→ `TIMEOUT`, other 9xxx → `DNS_FAILURE`, other codes → `PROBE_ERROR`. Not bound
to an adapter, so never VERIFIED: completed lookups are PARTIALLY_VERIFIED.

## Tests

`python -m pytest tests/test_probes_tcp.py tests/test_probes_dns.py tests/test_probes_https.py tests/test_probes_system.py tests/test_probes_policy.py`

331 tests run fully offline. The shared fakes are in `tests/test_probes_fakes.py`.
- Fake sockets emulate the Windows option semantics observed on Windows 11 and
  record every option, bind, connect and byte.
- Real Windows APIs, loopback only: IP_UNICAST_IF and IPV6_UNICAST_IF set and
  read back on the loopback interface (the wrong byte order is rejected), and
  a bound connect through `_core.Run` to 127.0.0.1.
- Real TLS: a TLS server in a thread on `socket.socketpair()`, with a test CA,
  leaf, expired, wrong-host and untrusted certificates made at run time with
  `cryptography`.
- Real `DnsQueryEx` with `DNS_QUERY_NO_WIRE_QUERY` for `localhost` (cache only,
  nothing on the wire). The async completion, cancel, abandon and pending-cap
  paths use the real ctypes structures and the real callback thunk with a fake
  `DnsQueryEx`.
- The DNS parser survives 4,000 randomly mutated replies, raising only its two
  error types.

## Limitations

- No probe has been run against a real network; only loopback and the local
  resolver cache were used. Field behaviour still needs a run on the target PC.
- `TCP_FAIL_CONNECT_ON_ICMP_ERROR` uses the ws2ipdef.h value 18 (Microsoft Learn
  documents the option, not its number). It is best effort and ignored if refused.
  Without it, ICMP unreachable shows as `TIMEOUT`.
- TLS is OpenSSL, not SChannel. Missing intermediates are not fetched over AIA,
  and revocation is not checked. A server that does not send its full chain
  gives `TLS_FAILURE`.
- No EDNS and no DNSSEC validation. Resolver answers are checked for structure
  and chain only (HTTPS also checks that they are public).
- HTTP/1.1 GET only. The body is compared byte for byte, without decoding.
- If Windows never calls back for 4 timed-out system lookups, `system_dns`
  stays `resolver_busy` until it does. This is deliberate: it fails closed
  rather than piling up native requests.
- Main's `route()` returns `weak_host_send` when any connected interface has
  weak host send enabled (Hyper-V switches, ICS, some VPNs). Every probe is then
  `PROBE_ERROR` by design, because egress cannot be proven.
