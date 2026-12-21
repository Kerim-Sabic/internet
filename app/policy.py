"""Pure scheduling rules. Nothing in this module opens a socket."""
from __future__ import annotations

import ipaddress
import math
from dataclasses import dataclass, field
from statistics import median

from .model import Adapter, PATHS, Sample, UNKNOWN
from .settings import PRIVATE

PUBLIC_TCP = ("1.1.1.1", "8.8.8.8", "9.9.9.9")
PUBLIC_V6 = ("2606:4700:4700::1111", "2001:4860:4860::8888", "2620:fe::fe")
WEB = (("Google", "https://www.google.com/generate_204", 204),
       ("Cloudflare", "https://cp.cloudflare.com/generate_204", 204))
DOMAINS = ("www.google.com", "www.cloudflare.com", "www.wikipedia.org", "www.apple.com")
ACTIVE_STATES = {"PARTIALLY_VERIFIED", "VERIFIED", "UNVERIFIED"}
NETWORK_FAILURES = {"TIMEOUT", "NETWORK_UNREACHABLE", "HOST_UNREACHABLE"}


@dataclass(frozen=True)
class Job:
    kind: str
    target: str
    adapter: Adapter | None = None
    period: int = 1
    offset: float = 0.0
    args: tuple = ()
    extra: dict = field(default_factory=dict)

    @property
    def path(self):
        return self.adapter.path if self.adapter else "System"

    @property
    def key(self):
        return self.path, self.kind, self.target


def valid_on_link(a: Adapter, dest: str) -> bool:
    """Exclude broadcast, local machine, arbitrary or off-subnet device targets."""
    try:
        ip = ipaddress.IPv4Address(dest)
        net = ipaddress.IPv4Network((a.address, a.prefix), strict=False)
        return (a.prefix >= 8 and ip in net and str(ip) != a.address and
                ip not in (net.network_address, net.broadcast_address) and
                any(ip in block for block in PRIVATE))
    except ValueError:
        return False


def site_state(a: Adapter, cfg) -> str:
    if not a.up or a.state not in ACTIVE_STATES:
        return a.state
    if not a.address:
        return "NO_ADDRESS"
    if a.address.startswith("169.254."):
        return "SELF_ASSIGNED_ADDRESS"
    if not a.gateway:
        return "NO_GATEWAY"
    if a.details.get("vpn_active"):
        return "VPN_INTERFERENCE"
    if a.gateway != cfg["expected_gateway"]:
        return "WRONG_NETWORK"
    expected = cfg.get("wifi_network" if a.path=="Wi-Fi" else "ethernet_network")
    if expected:
        if not a.details.get("gateway_identity"):
            return "INITIALIZING"  # Wait for an existing cache entry to confirm the site.
        if a.details["gateway_identity"] != expected:
            return "WRONG_NETWORK"
    if (a.path == "Wi-Fi" and cfg["expected_ssid"] and
            a.details.get("ssid") != cfg["expected_ssid"]):
        return "WRONG_NETWORK"
    return a.state


def pick(adapters: list[Adapter], cfg) -> dict[str, Adapter]:
    result = {}
    for path, pref in zip(PATHS, ("ethernet_guid", "wifi_guid")):
        group = [a for a in adapters if a.path == path]
        if cfg[pref]:
            group = [a for a in group if a.guid.casefold() == cfg[pref].casefold()]
        if not group:
            result[path] = Adapter(path, state="DISCONNECTED",
                                   details={"absent": True, "pinned": bool(cfg[pref])})
            continue
        result[path] = max(group, key=lambda a: (a.up, a.gateway == cfg["expected_gateway"],
                                                  bool(a.gateway), bool(a.address), -a.index))
    return result


def resolver_set(a: Adapter, ipv6=False):
    result = {}
    pairs = [(a.gateway, "gateway"), *((ip, "dhcp") for ip in a.dns[:4]),
             ("1.1.1.1", "cloudflare"), ("8.8.8.8", "google")]
    if ipv6 and a.details.get("ipv6"):
        pairs.extend([(PUBLIC_V6[0], "cloudflare"), (PUBLIC_V6[1], "google")])
    for addr, role in pairs:
        try:
            ip = ipaddress.ip_address(addr.split("%")[0])
        except (ValueError, AttributeError):
            continue
        if ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local:
            continue
        if ip.version == 6 and (not ipv6 or not a.details.get("ipv6")):
            continue
        roles = result.setdefault(str(ip), [])
        if role not in roles:
            roles.append(role)
    return result


def plan(tick: int, adapters: dict[str, Adapter], cfg: dict, enhanced=False, snapshot=False):
    """One second of aligned work. Offsets spread independent endpoints."""
    domain = DOMAINS[(tick // 5) % len(DOMAINS)]
    any_external = False
    for a in adapters.values():
        if not a.up or not a.index:
            continue
        if tick % 10 == 0 or snapshot:
            yield Job("counters", a.path, a, 10, 0.05)
        if a.path == "Wi-Fi" and (tick % 5 == 0 or snapshot):
            yield Job("wifi", "association", a, 5, 0.12)
        state = site_state(a, cfg)
        if not a.address or a.state not in ACTIVE_STATES:
            continue
        if valid_on_link(a, a.gateway) and state != "VPN_INTERFERENCE":
            yield Job("gateway", a.gateway, a, 1, 0.0, (a.gateway,))
        if (tick % 60 == 0 or snapshot) and a.gateway:
            yield Job("route", a.gateway, a, 60, 0.08, (a.gateway, a.address))
        if state not in ACTIVE_STATES:
            continue
        if cfg["site_confirmed"]:
            for i, d in enumerate(cfg["devices"]):
                if (tick % 5 == i // 4 and d["connection"] != "USB" and
                        valid_on_link(a, d["address"]) and d["address"] != a.gateway):
                    yield Job("device", d["id"], a, 5, 0.12 + 0.14 * (i % 4),
                              (d["address"],), {"role": d["role"], "connection": d["connection"]})
        if not (cfg["external"] and cfg["site_confirmed"]):
            continue
        any_external = True
        if tick % 2 == 0 or enhanced:
            for i, dest in enumerate(PUBLIC_TCP):
                extra = bool(enhanced and tick % 2)
                yield Job("tcp", dest, a, 1 if extra else 2, 0.05 + i * 0.15, (dest,),
                          {"family": 4, "extra_check":extra})
        if cfg["ipv6"] and a.details.get("ipv6") and tick % 10 == 1:
            for i, dest in enumerate(PUBLIC_V6):
                yield Job("tcp6", dest, a, 10, 0.15 + i*0.15, (dest,), {"family": 6})
        if tick % 5 == 0:
            qt = "AAAA" if (tick // (len(DOMAINS)*5)) % 2 else "A"
            for i, (server, roles) in enumerate(resolver_set(a,cfg["ipv6"]).items()):
                yield Job("dns", server, a, 5, 0.16 + i * 0.08,
                          (server, domain, qt), {"roles": roles, "domain":domain, "qtype":qt})
        services = list(WEB)
        if cfg["cloud_url"] and cfg["site_confirmed"]:
            services.append(("Ordering service", cfg["cloud_url"], cfg["cloud_status"]))
        for i, (label, url, status) in enumerate(services):
            if tick % 15 == 1 + i * 5:
                # A connection using a different resolver can mask a site DNS failure.
                chosen = next((ip for ip in a.dns if ip in resolver_set(a)), a.gateway)
                if chosen:
                    yield Job("https", label, a, 15, 0.34, (chosen, url, status),
                              {"provider": label, "resolver": chosen})
    # The Windows resolver cannot be bound. Suppress its diagnostic query if
    # even one active default route may use an unintended network.
    default_safe = all(not a.up or (site_state(a,cfg) in ACTIVE_STATES and
                       not a.details.get("virtual_default_route")) for a in adapters.values())
    if any_external and default_safe and tick % 5 == 0:
        yield Job("system_dns", "Windows", None, 5, 0.8, (domain,), {"domain":domain})
    if tick % 10 == 0 or snapshot:
        yield Job("health", "monitor", None, 10, 0.0)
    if tick % 30 == 0 or snapshot:
        yield Job("event_poll", "Windows", None, 30, 0.23)


def independent(a: dict, b: dict) -> bool:
    return bool(a.get("index") and b.get("index") and a["index"] != b["index"] and
                a.get("source") and b.get("source") and a["source"] != b["source"] and
                not (a.get("guid") and b.get("guid") and
                     str(a["guid"]).casefold() == str(b["guid"]).casefold()))


def quorum(rows: list[dict], expected=PUBLIC_TCP) -> dict:
    """Internet verdict from one path and one aligned batch only."""
    one = min(rows, key=lambda r:(r["requested_ms"],r["path"],r["target"]))
    same_batch = len({(r["path"], r["generation"], r["details"].get("session"),
                       r["details"].get("epoch_ms",r["requested_ms"])) for r in rows})==1
    usable = {r["target"]:r for r in rows if r["verification"] == "VERIFIED" and r["baseline"]
              and r["generation"] == one["generation"] and r["target"] in expected
              and r["path"] == one["path"]
              and r["details"].get("index") and r["details"].get("source")
              and r["details"].get("session") == one["details"].get("session")
              and r["details"].get("site") is not False and
              r["details"].get("epoch_ms", r["requested_ms"]) ==
              one["details"].get("epoch_ms", one["requested_ms"])}
    passed = [r for r in usable.values() if r["outcome"] in ("SUCCESS","LATE_RESPONSE")]
    refused = [r for r in usable.values() if r["outcome"] == "CONNECTION_REFUSED"]
    failures = [r for r in usable.values() if r["outcome"] in NETWORK_FAILURES]
    intact = len({(r["details"].get("source"),r["details"].get("index"),
                   r["details"].get("guid")) for r in usable.values()}) == 1
    success = bool(passed) and intact and same_batch
    down = not (passed or refused) and len(failures) >= 2 and intact and same_batch
    latencies = [r["latency_ms"] for r in passed if r["latency_ms"] is not None]
    witness = (passed or failures or rows)[0]
    detail = {k:witness["details"].get(k) for k in
              ("source","index","guid","site","site_state","session","epoch_ms")}
    detail.update(successes=sorted(r["target"] for r in passed),
                  failures=sorted(r["target"] for r in failures),
                  refused=sorted(r["target"] for r in refused), derived=True)
    return Sample(one["details"].get("epoch_ms", one["requested_ms"]), min(r["started_ms"] for r in rows),
                  max(r["finished_ms"] for r in rows), max(r["elapsed_ms"] for r in rows),
                  max(r["delay_ms"] for r in rows), one["path"], "internet", "multi",
                  "SUCCESS" if success else "NETWORK_UNREACHABLE" if down else "TARGET_UNVERIFIED",
                  "VERIFIED" if success or down else "UNVERIFIED",
                  median(latencies) if latencies else None, detail, one["interval_ms"],
                  one["generation"], success or down).to_dict()


def counter_rates(before: dict | None, current: dict, elapsed_s: float, bits=64):
    """Deltas are per monitored NIC. Ambiguous decreases are counter resets."""
    if not before or not 0 < elapsed_s <= 60:
        return {"delta_state":"baseline"}
    result = {"delta_state":"ok", "seconds":elapsed_s}
    for field in ("rx_bytes","tx_bytes","rx_packets","tx_packets",
                  "rx_errors","tx_errors","rx_discards","tx_discards"):
        old, new = before.get(field), current.get(field)
        if not isinstance(old,int) or not isinstance(new,int) or min(old,new)<0:
            continue
        if new < old:
            if old >= (1<<bits)*0.999 and new < (1<<bits)*0.001:
                delta = (1<<bits) - old + new
                result["delta_state"] = "rollover"
            else:
                return {"delta_state":"reset"}
        else:
            delta = new-old
        if field.endswith("_bytes"):
            mbps = delta * 8 / elapsed_s / 1_000_000
            speed = current.get("speed_mbps")
            if speed and mbps > speed * 1.2:
                return {"delta_state":"inconsistent"}
            result[field[:2]+"_mbps"] = mbps
        result[field+"_delta"] = delta
    return result
