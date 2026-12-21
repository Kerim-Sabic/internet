"""Probe-based findings and the evaluation pass that ties all findings together.

Layers per path: gateway -> internet -> DNS -> HTTPS, plus devices and latency. Two paths are
only compared when both carry VERIFIED rows from different interface indexes AND different
source addresses (app.policy.independent); two default routes alone prove nothing.
"""
from __future__ import annotations

from .common import (ACTIVE_SITE, CONF_CONFIRMED, CONF_STRONG, CONF_WEAK, CONF_PLAUSIBLE, CONF_UNKNOWN, CONFIRMED,
                     DEGRADED, INSUFFICIENT, RECOVERING, fmt_s)
from .rules import (PATH_BS, below, counter_findings, equipment_findings, event_findings, finding,
                    link_findings,
                    monitor_findings, wifi_findings)

PATHS = ("Ethernet", "Wi-Fi")
TRACKED = {"gateway", "loss", "internet", "dns", "dns_resolver", "https", "target", "device",
           "system_dns", "wan", "latency"}


# ---------------------------------------------------------------- helpers
class Group:
    def __init__(self, trs, now):
        self.all = trs
        self.fresh = [t for t in trs if not t.stale(now)]
        self.based = [t for t in self.fresh if t.has_baseline]
        self.down = [t for t in self.based if t.status == CONFIRMED]
        self.failing = [t for t in self.based if t.status in (CONFIRMED, DEGRADED) and t.fail_run]
        self.recovering = [t for t in self.based if t.status == RECOVERING]
        # "ok" means the latest classified row succeeded; unknown rows do not keep it alive.
        self.ok = [t for t in self.fresh if t.ok_run > 0 and t.status != CONFIRMED and
                   t.recent and t.recent[-1] in ("ok", "late")]
        self.weak = [t for t in self.fresh if t.status == INSUFFICIENT]

    @property
    def all_down(self):
        return bool(self.down) and len(self.down) == len(self.based) and not self.ok

    @property
    def any_ok(self):
        return bool(self.ok) and not self.failing


def timing(trs) -> dict:
    eps = [t.episode for t in trs if t.episode]
    if not eps:
        return {}
    lhs = [e["last_healthy_ms"] for e in eps if e["last_healthy_ms"] is not None]
    lh = max(lhs) if lhs else None
    firsts = [e["first_failure_ms"] for e in eps]
    after = [f for f in firsts if lh is None or f >= lh]
    conf = [e["confirmed_ms"] for e in eps if e["confirmed_ms"] is not None]
    rec = [e["first_recovery_ms"] for e in eps if e.get("first_recovery_ms")]
    return {"last_healthy_ms": lh, "first_failure_ms": min(after) if after else max(firsts),
            "confirmed_ms": max(conf) if conf else None,
            "last_failure_ms": max(e["last_failure_ms"] for e in eps),
            "first_recovery_ms": max(rec) if rec and len(rec) == len(eps) else None}


def closed_timing(trs) -> dict:
    eps = [t.last_episode for t in trs if t.last_episode and t.episode is None]
    if not eps:
        return {}
    return {"first_recovery_ms": max(e.get("first_recovery_ms") or e["recovered_ms"] for e in eps),
            "recovered_ms": max(e["recovered_ms"] for e in eps)}


def describe(t) -> str:
    last = t.last
    via = f" via interface {last['index']}" if last.get("index") else ""
    what = {"gateway": "gateway ICMP", "tcp": "TCP", "tcp6": "TCP (IPv6)", "dns": "DNS",
            "https": "HTTPS", "device": "device", "internet": "Internet quorum",
            "system_dns": "Windows DNS", "service": "service"}.get(t.kind, t.kind)
    return (f"{t.fail_run} consecutive verified {what} failures to {t.target}{via} "
            f"(last: {last.get('outcome')}).")


def site_counted(trs) -> bool:
    """Restaurant downtime only when every supporting row says the site is confirmed."""
    return bool(trs) and all(t.last.get("site") is True for t in trs)


def raw_down(tcp: "Group") -> tuple[bool, str]:
    """Aggregate Internet outage from raw TCP rows (fallback when no usable quorum).

    Needs >=2 distinct baselined destinations confirmed down with only unanswered failures,
    no refusal anywhere on the path, no reply, and contemporaneous evidence (same session and
    epoch when supplied, else last failures within one interval + 1.5 s)."""
    if any(t.refused_only for t in tcp.fresh):
        return False, "A destination or middlebox refused connections; refusals never establish an outage."
    down = [t for t in tcp.based if t.unanswered_down]
    if len({t.target for t in down}) < 2:
        return False, "Fewer than two distinct destinations went unanswered."
    if tcp.ok or len(down) != len(tcp.based):
        return False, "Other destinations still reply."
    sessions = {t.last.get("session") for t in down}
    epochs = {t.last.get("epoch_ms") for t in down}
    if None not in sessions and len(sessions) > 1:
        return False, "Failures come from different recorder sessions."
    if None not in epochs:
        if len(epochs) > 1:
            return False, "Failures come from different check epochs."
    else:
        times = [t.last_fail_t for t in down]
        if max(times) - min(times) > max(t.interval for t in down) + 1500:
            return False, "Failures were not observed at the same time."
    return True, ""


def contemporaneous(a, b) -> tuple[bool, str]:
    """Two paths' latest evidence describes the same moment from distinct interfaces."""
    la, lb = a.last, b.last
    if not independent(a, b):
        return False, ("Ethernet and Wi-Fi were not proven independent (same or missing interface "
                       "index or source address).")
    if la.get("guid") and lb.get("guid") and la["guid"] == lb["guid"]:
        return False, "Both paths reported the same adapter GUID."
    if la.get("session") is not None and lb.get("session") is not None and la["session"] != lb["session"]:
        return False, "The two paths' evidence comes from different recorder sessions."
    if la.get("epoch_ms") is not None and lb.get("epoch_ms") is not None:
        if la["epoch_ms"] != lb["epoch_ms"]:
            return False, "The two paths' evidence comes from different check epochs."
    elif abs((a.last_fail_t or 0) - (b.last_fail_t or 0)) > 1500:
        return False, "The two paths' failures were not observed within 1.5 s of each other."
    return True, ""


def quorum_usable(g: "Group") -> bool:
    """The recorder quorum is used once it has a baseline and its latest row was not rejected."""
    return bool(g.based) and all(t.recent and t.recent[-1] != "unknown" for t in g.based)


def independent(a, b) -> bool:
    la, lb = a.last, b.last
    return bool(la.get("verification") == "VERIFIED" and lb.get("verification") == "VERIFIED" and
                la.get("index") and lb.get("index") and la["index"] != lb["index"] and
                la.get("source") and lb.get("source") and la["source"] != lb["source"])


def trackers_for(eng, key: tuple) -> list:
    k = key[0]
    if k in ("gateway", "loss"):
        return eng.tracker_list(key[1], "gateway")
    if k == "internet":
        return internet_trackers(eng, key[1])
    if k == "dns":
        return eng.tracker_list(key[1], "dns")
    if k in ("dns_resolver", "https", "target") and len(key) >= 3:
        return [t for t in eng.trackers.values() if t.path == key[1] and t.target == key[2] and
                t.kind in ({"dns"} if k == "dns_resolver" else {"https"} if k == "https"
                           else {"tcp", "tcp6"})]
    if k == "device":
        return [t for t in eng.tracker_list(None, "device") if t.target == key[1]]
    if k == "system_dns":
        return eng.tracker_list("System", "system_dns")
    if k == "wan":
        return internet_trackers(eng, "Ethernet") + internet_trackers(eng, "Wi-Fi")
    if k == "latency" and len(key) >= 3:
        return eng.tracker_list(key[1], key[2])
    return []


def sub_keys(eng, path: str, devices: bool = True) -> list[tuple]:
    """Narrower keys on a path that a broader finding explains."""
    keys = []
    for t in eng.trackers.values():
        if t.path != path:
            continue
        if t.kind in ("tcp", "tcp6"):
            keys.append(("target", path, t.target))
        elif t.kind == "dns":
            keys.append(("dns_resolver", path, t.target))
        elif t.kind == "https":
            keys.append(("https", path, t.target))
        elif t.kind == "device" and devices:
            keys.append(("device", t.target))
        elif t.kind in ("gateway", "internet"):
            keys.append(("latency", path, t.kind))
    return sorted(set(keys))


def internet_trackers(eng, path):
    derived = [t for t in eng.tracker_list(path, "internet") if t.has_baseline]
    return derived if derived else eng.tracker_list(path, ("tcp", "tcp6"))


# ---------------------------------------------------------------- per path
def path_findings(eng, path: str, now: int, ctx: dict) -> list[dict]:
    out = []
    pbs = PATH_BS[path]
    L = eng.links[path]
    if L.up and L.site_state and (L.vpn or L.site_state not in ACTIVE_SITE):
        # Off-site, VPN or unqualified adapter: probe failures are not restaurant evidence.
        return out
    gw = Group(eng.tracker_list(path, "gateway"), now)
    derived = Group(eng.tracker_list(path, "internet"), now)
    tcp = Group(eng.tracker_list(path, ("tcp", "tcp6")), now)
    # The recorder's per-path quorum (re-checked by the engine against raw rows of the same epoch)
    # is preferred; otherwise raw TCP with the stricter raw_down() rule.
    use_quorum = quorum_usable(derived)
    inet = derived if use_quorum else tcp
    if use_quorum:
        inet_down, why_not = derived.all_down, ""
    else:
        inet_down, why_not = raw_down(tcp)
    inet_ok = bool(inet.ok) and not inet.down
    ctx[path] = {"gw": gw, "inet": inet, "inet_down": inet_down, "inet_ok": inet_ok,
                 "quorum": use_quorum}
    devices = Group(eng.tracker_list(path, "device"), now)
    # Gateway layer.
    if gw.all_down:
        trs = gw.down
        if inet_ok:
            out.append(finding(("loss", path), "gateway", "gateway_icmp",
                               f"Gateway stopped answering ping on {path}; Internet still works",
                               f"Ruter (gateway) ne odgovara na ping na {pbs}; internet radi", [path],
                               "degraded", CONF_WEAK, timing=timing(trs),
                               evidence=[describe(t) for t in trs],
                               contradictions=[f"Verified Internet checks on {path} succeed."],
                               alternatives=["The router may rate-limit or block ICMP."],
                               action="No action unless staff report problems.",
                               next_test="Check the router's ICMP settings."))
        else:
            ev = [describe(t) for t in trs]
            missing = []
            if inet_down:
                ev.append(f"Internet checks on {path} also fail.")
            elif not inet.fresh:
                missing.append(f"No current Internet checks on {path} to corroborate.")
            dev_down = [t for t in devices.failing]
            if dev_down:
                ev.append(f"{len(dev_down)} local device(s) also stopped replying on {path}.")
            out.append(finding(("gateway", path), "gateway", "gateway_unreachable",
                               f"Local router (gateway) not replying on {path}",
                               f"Lokalni ruter (gateway) ne odgovara na {pbs}", [path], "confirmed",
                               CONF_CONFIRMED if (inet_down or dev_down) else CONF_STRONG,
                               timing=timing(trs + inet.down), evidence=ev, missing=missing,
                               alternatives=["Switch or cable between the computer and router.",
                                             "Router restart or power loss."],
                               action="Check router power and lights, then the switch and cable.",
                               next_test="Ping the router from another device on the same network.",
                               downtime=site_counted(trs), absorbs=[("loss", path), ("internet", path),
                                                                    ("dns", path)] + sub_keys(eng, path)))
    elif gw.failing:
        trs = gw.failing
        out.append(finding(("loss", path), "gateway", "gateway_loss",
                           f"Packet loss to the local router on {path}",
                           f"Gubitak paketa prema ruteru na {pbs}", [path], "degraded", CONF_PLAUSIBLE,
                           timing=timing(trs), evidence=[describe(t) for t in trs],
                           action="Watch for repeats; check cable, Wi-Fi signal and switch port errors."))
    gw_ok = bool(gw.ok) and not gw.down
    # Internet layer.
    loss_emitted = False
    if inet_down and not gw.all_down:
        trs = inet.down
        ev = [describe(t) for t in trs[:4]]
        missing, contra = [], []
        if gw_ok:
            ev.append(f"The local router on {path} replied during the same period; the failure point "
                      "appears to be beyond it. The cause is not identified.")
        elif not gw.fresh:
            missing.append(f"Gateway reachability on {path} is not measured.")
        if not use_quorum:
            missing.append("Based on raw destination checks (no usable recorder quorum).")
        out.append(finding(("internet", path), "internet", "internet_path",
                           f"Internet unreachable on {path}", f"Internet nedostupan na {pbs}", [path],
                           "confirmed", CONF_CONFIRMED if use_quorum else CONF_STRONG,
                           timing=timing(trs), evidence=ev,
                           missing=missing, contradictions=contra,
                           alternatives=["Router WAN or modem fault (not proven).",
                                         "Upstream or provider outage (not proven)."],
                           action="Check the router WAN light and modem; compare with another path.",
                           next_test="Test from a phone on mobile data to separate site and provider.",
                           downtime=site_counted(trs),
                           absorbs=[("dns", path)] + sub_keys(eng, path, devices=False)))
    elif not gw.all_down and not inet.ok and (
            (use_quorum and derived.failing) or
            (not use_quorum and not any(t.refused_only for t in tcp.fresh) and
             len({t.target for t in tcp.failing if t.run_refused == 0}) >= 2)):
        trs = inet.failing
        loss_emitted = True
        out.append(finding(("internet", path), "internet", "internet_loss",
                           f"Internet checks failing on {path}", f"Internet provjere ne uspijevaju na {pbs}",
                           [path], "degraded", CONF_PLAUSIBLE, timing=timing(trs),
                           evidence=[describe(t) for t in trs[:4]],
                           missing=[why_not] if why_not else [],
                           action="Watching for confirmation.",
                           absorbs=[("dns", path)] + sub_keys(eng, path, devices=False)))
    elif inet.weak and not inet.ok and not inet.based:
        out.append(finding(("internet", path), "internet", "internet_unverified",
                           f"Internet checks fail on {path} without a baseline",
                           f"Internet provjere na {pbs} ne uspijevaju bez osnovne linije", [path],
                           "insufficient", CONF_UNKNOWN,
                           evidence=[f"{len(inet.weak)} target(s) never succeeded under the current adapter identity."],
                           missing=["No successful check under the current adapter identity; "
                                    "this cannot be counted as an outage."],
                           action="Check site settings, firewall and route verification.",
                           timing={"first_failure_ms": min(t.last_t for t in inet.weak)}))
    # Per-destination diagnostics are kept whenever no aggregate outage explains them.
    if not inet_down and not loss_emitted and not gw.all_down and tcp.failing:
        replying = len(tcp.ok)
        for t in tcp.failing:
            level = "confirmed" if t.status == CONFIRMED else "degraded"
            if t.refused_only:
                out.append(finding(("target", path, t.target), "internet", "target_refused",
                                   f"{t.target} refused connections on {path}",
                                   f"{t.target} odbija veze na {pbs}", [path], level, CONF_STRONG,
                                   timing=timing([t]), evidence=[describe(t)],
                                   missing=["A refusal is a reply from the destination or a device in "
                                            "between; it does not show an Internet outage."],
                                   alternatives=["Destination service closed or filtered.",
                                                 "Local firewall or proxy rejecting the connection."],
                                   action="Check firewall or proxy rules if this destination matters.",
                                   downtime=False))
                continue
            out.append(finding(("target", path, t.target), "internet", "partial_target",
                               f"Partial: {t.target} unreachable on {path}",
                               f"Djelimično: {t.target} nedostupan na {pbs}", [path], level,
                               CONF_STRONG if replying else CONF_PLAUSIBLE,
                               timing=timing([t]), evidence=[describe(t)],
                               contradictions=[f"{replying} other Internet target(s) reply on {path}."]
                               if replying else [],
                               missing=[] if replying else
                               ["One destination alone does not establish an Internet outage."],
                               action="Usually outside the restaurant; no action unless it persists.",
                               next_test="Check whether the destination itself is down.",
                               downtime=False))
    # DNS layer.
    dns = Group(eng.tracker_list(path, "dns"), now)
    if not inet_down and not gw.all_down:
        if dns.all_down and inet_ok:
            trs = dns.down
            out.append(finding(("dns", path), "dns", "dns_only", f"DNS failing while Internet works ({path})",
                               f"DNS ne radi dok internet radi ({pbs})", [path], "confirmed",
                               CONF_CONFIRMED if len(trs) >= 2 else CONF_STRONG, timing=timing(trs),
                               evidence=[describe(t) for t in trs[:4]] +
                               [f"Verified TCP checks on {path} still succeed."],
                               action="Check the router's DNS settings or set alternative DNS servers.",
                               next_test="Query a public resolver directly from another device.",
                               downtime=site_counted(trs),
                               absorbs=[("dns_resolver", path, t.target) for t in dns.all]))
        else:
            for t in dns.failing:
                if not dns.ok:
                    continue
                role = t.role or "resolver"
                out.append(finding(("dns_resolver", path, t.target), "dns", "dns_resolver",
                                   f"DNS server {t.target} ({role}) failing on {path}",
                                   f"DNS server {t.target} ({role}) ne odgovara na {pbs}", [path],
                                   "confirmed" if t.status == CONFIRMED else "degraded", CONF_STRONG,
                                   timing=timing([t]), evidence=[describe(t)],
                                   contradictions=[f"{len(dns.ok)} other resolver(s) answer on {path}."],
                                   action="Devices using this resolver may fail; review DHCP DNS settings."))
    # HTTPS layer (TLS / application), only when transport and DNS work.
    https = Group(eng.tracker_list(path, "https"), now)
    if inet_ok and not dns.all_down and not gw.all_down:
        for t in https.failing:
            out_c = t.last.get("outcome")
            ftype, label = {"TLS_FAILURE": ("tls", "TLS failure"),
                            "UNEXPECTED_RESPONSE": ("application", "unexpected response"),
                            "DNS_FAILURE": ("https_dns", "name lookup failure")}.get(out_c, ("https", "failure"))
            out.append(finding(("https", path, t.target), "https", ftype,
                               f"HTTPS {label}: {t.target} on {path}",
                               f"HTTPS greška ({label}): {t.target} na {pbs}", [path],
                               "confirmed" if t.status == CONFIRMED else "degraded",
                               CONF_STRONG if t.status == CONFIRMED else CONF_PLAUSIBLE, timing=timing([t]),
                               evidence=[describe(t), f"TCP to Internet targets works on {path}."],
                               alternatives=["Captive portal or filtering proxy.", "Service outage."],
                               action="Check for a captive portal, proxy or the service's status page.",
                               downtime=site_counted([t]) and "order" in t.target.lower()))
    # Devices: only device-specific when the local router replies on the same path.
    for t in devices.failing:
        if gw.all_down:
            continue
        ctx.setdefault("devices", []).append((t, gw_ok))
    # Latency degradation (never a failure).
    for t in gw.fresh + inet.fresh:
        if t.slow and not t.fail_run:
            lv = t.latency.to_dict()
            out.append(finding(("latency", path, t.kind), "gateway" if t.kind == "gateway" else "internet",
                               "latency_shift", f"Higher latency on {path} ({t.kind})",
                               f"Povećano kašnjenje na {pbs} ({t.kind})", [path], "degraded", CONF_PLAUSIBLE,
                               evidence=[f"Replies from {t.target} rose well above the learned baseline "
                                         f"of {lv['level']:.1f} ms."],
                               action="Check for heavy uploads, Wi-Fi interference or a busy router.",
                               timing={"first_failure_ms": t.latency.shift_since or t.last_t}))
            break
    return out


def device_findings(ctx: dict) -> list[dict]:
    out, seen = [], set()
    for t, gw_ok in ctx.get("devices", []):
        if t.target in seen:
            continue
        seen.add(t.target)
        role = (t.role or "Device").lower()
        dom = "pos" if "pos" in role else "printer" if "printer" in role else "device"
        name = {"pos": "POS terminal", "printer": "Printer"}.get(dom, (t.role or "Device"))
        bs = {"pos": "POS terminal", "printer": "Štampač"}.get(dom, "Uređaj")
        out.append(finding(("device", t.target), dom, dom + "_unreachable",
                           f"{name} {t.target} not replying", f"{bs} {t.target} ne odgovara",
                           [t.path], "confirmed" if t.status == CONFIRMED else "degraded",
                           CONF_STRONG if (t.status == CONFIRMED and gw_ok) else CONF_PLAUSIBLE,
                           timing=timing([t]), evidence=[describe(t)] +
                           (["The local router replies on the same path."] if gw_ok else []),
                           missing=[] if gw_ok else ["Local router reachability is not confirmed."],
                           alternatives=["Device switched off or asleep.", "Device cable or Wi-Fi."],
                           action=f"Check the {name.lower()} power, cable and network settings with staff.",
                           extra={"device": t.target, "role": t.role}))
    return out


def shared_findings(eng, now: int, ctx: dict) -> list[dict]:
    a, b = ctx.get("Ethernet"), ctx.get("Wi-Fi")
    if not a or not b or not (a["inet_down"] and b["inet_down"]):
        return []
    if a["gw"].all_down or b["gw"].all_down:
        return []
    ok, reason = False, ""
    for ta in a["inet"].down:
        for tb in b["inet"].down:
            ok, reason = contemporaneous(ta, tb)
            if ok:
                break
        if ok:
            break
    if not ok:
        ctx["not_independent"] = reason
        return []
    ga, gb = eng.links["Ethernet"].gateway, eng.links["Wi-Fi"].gateway
    same = bool(ga) and ga == gb
    ev = [f"Internet checks failed on Ethernet and Wi-Fi at the same time from distinct interfaces "
          f"(index {ta.last['index']} and {tb.last['index']})."]
    if a["gw"].ok and b["gw"].ok:
        ev.append("Both local gateways replied during the same period.")
    if same:
        ev.append("Both paths report the same gateway address. That alone does not show one physical "
                  "router, a forwarding fault or any specific cause.")
    wan_down = [r for r in eng.router if r[2] in ("down", "disconnected") and now - r[0] <= 900_000]
    los = [r for r in eng.router if r[1] is True and now - r[0] <= 1_800_000]
    missing = ["A provider-side fault is not proven by these checks.",
               "The location of the failure is inferred, not observed."]
    if not eng.router:
        missing.append("No router WAN or optical reading recorded.")
    if wan_down:
        ev.append("A router reading during this period shows the WAN disconnected.")
    if los:
        ev.append("A router reading during this period shows optical signal loss (LOS).")
    trs = a["inet"].down + b["inet"].down
    return [finding(("wan",), "wan", "dual_path_internet",
                    "Internet unreachable on both paths — common upstream suspected",
                    "Internet nedostupan na obje veze — sumnja na zajednički uzrok prema internetu",
                    ["Ethernet", "Wi-Fi"], "confirmed", CONF_STRONG,
                    timing=timing(trs), evidence=ev, missing=missing,
                    alternatives=["Router or modem WAN fault (not proven).",
                                  "Upstream or provider outage (suspected, not confirmed).",
                                  "Two separate faults at the same time."],
                    action="Check the modem and router WAN status; if they show a fault, contact the "
                           "provider with these times.",
                    next_test="Check another site or a phone on mobile data.",
                    downtime=site_counted(trs),
                    extra={"same_gateway_address": same},
                    absorbs=[("internet", "Ethernet"), ("internet", "Wi-Fi")] +
                    sub_keys(eng, "Ethernet", devices=False) + sub_keys(eng, "Wi-Fi", devices=False))]


def system_dns_findings(eng, now: int, ctx: dict) -> list[dict]:
    g = Group(eng.tracker_list("System", "system_dns"), now)
    if not g.all_down:
        return []
    path_dns_ok = any(Group(eng.tracker_list(p, "dns"), now).ok for p in PATHS)
    if not path_dns_ok:
        return []
    return [finding(("system_dns",), "dns", "system_resolver", "Windows DNS resolution failing",
                    "Windows DNS razrješavanje ne radi", ["System"], "confirmed", CONF_STRONG,
                    timing=timing(g.down), evidence=[describe(t) for t in g.down] +
                    ["Direct DNS queries on an adapter still succeed."],
                    alternatives=["Local DNS client, hosts file or security software."],
                    action="Restart the DNS Client service or check security software on this computer.")]


# ---------------------------------------------------------------- evaluation
def closures(eng, now: int, findings: list[dict]) -> list[dict]:
    """Open incidents whose finding vanished: recovering, recovered or unresolved, never guessed."""
    present = {f["key"] for f in findings}
    absorbed = {tuple(k) for f in findings for k in f.get("absorbs") or []}
    out = []
    for key, inc in list(eng.book.open.items()):
        if key in present or key in absorbed or key[0] not in TRACKED:
            continue
        trs = trackers_for(eng, key)
        if not trs:
            continue
        fresh = [t for t in trs if not t.stale(now)]
        confirmed = inc.data.get("confirmed_ms") is not None
        if not fresh:
            if not confirmed:
                continue
            last = max((t.last_seen_t or 0) for t in trs)
            level = "unresolved" if now - last >= eng.unresolved_ms else "insufficient"
            out.append({"key": key, "level": level, "paths": [], "timing": {},
                        "missing": ["Checks stopped before recovery was observed."]})
        elif any(t.cut for t in fresh) and not any(t.episode for t in fresh) and \
                not closed_timing(fresh):
            out.append({"key": key, "level": "unresolved", "paths": [], "timing": {},
                        "missing": ["Adapter identity or recorder session changed before recovery "
                                    "was observed; earlier evidence was not carried over."]})
        elif any(t.fail_run > 0 for t in fresh):
            out.append({"key": key, "level": "hold", "paths": [], "timing": {}})
        elif any(t.status == RECOVERING or t.episode for t in fresh):
            open_eps = [t for t in fresh if t.episode]
            out.append({"key": key, "level": "recovering", "paths": [],
                        "timing": timing(open_eps) if open_eps else {}})
        else:
            out.append({"key": key, "level": "recovered", "paths": [], "timing": closed_timing(fresh)})
    return out


def evaluate(eng, now: int) -> list[dict]:
    ctx: dict = {}
    found = monitor_findings(eng, now) + link_findings(eng, now)
    for p in PATHS:
        found += path_findings(eng, p, now, ctx)
    found += shared_findings(eng, now, ctx) + device_findings(ctx) + system_dns_findings(eng, now, ctx)
    found += wifi_findings(eng, now) + counter_findings(eng, now) + event_findings(eng, now)
    trouble = [L.down_t for L in (eng.links["Ethernet"],) if L.down_t]
    trouble += [t.last_fail_t for t in eng.tracker_list("Ethernet", "gateway") if t.last_fail_t]
    trouble += [r[0] for r in eng.counters["Ethernet"] if r[1] > 0]
    found += equipment_findings(eng, now, trouble)
    active = [f for f in found if f["level"] in ("confirmed", "degraded", "insufficient", "recovering")]
    if ctx.get("not_independent"):
        for f in active:
            if f["key"][0] == "internet":
                f["missing"].append("Paths not compared: " + ctx["not_independent"])
    for f in active:
        if f["level"] == "confirmed" and not f.get("downtime") and \
                f.get("domain") in ("internet", "wan", "gateway", "dns", "https", "ethernet", "wifi", "lan") \
                and f["key"][0] not in ("target", "dns_resolver", "loss", "speed", "interface"):
            f["missing"].append("Not counted as restaurant downtime: supporting rows were not all "
                                "marked as the confirmed site.")
        if f["key"][0] in TRACKED:
            trs = trackers_for(eng, f["key"])
            ids = sorted({f"{t.path}:{t.generation}:{t.session}" for t in trs})
            f["extra"]["identity"] = "|".join(ids)
            if f["level"] == "confirmed" and any(t.last.get("site") is not True
                                                 for t in trs if t.fail_run and t.has_baseline):
                f["extra"]["site_excluded"] = True
    if eng.recent_events(now - 600_000, now, ("port_exhaustion",)):
        for f in active:
            if f.get("domain") in ("internet", "wan", "dns", "https"):
                f["missing"].append("Windows reported local port exhaustion; connection failures may be local.")
                if f.get("confidence") in (CONF_CONFIRMED, CONF_STRONG):
                    f["confidence"] = CONF_PLAUSIBLE
    if any(f["key"] == ("monitor", "load") for f in active):
        for f in active:
            if f.get("type") == "latency_shift":
                f["missing"].append("The monitoring computer was heavily loaded; the latency rise "
                                    "may be local.")
                f["confidence"] = CONF_WEAK
    if eng.source_error_t is not None and now - eng.source_error_t <= 600_000:
        for f in active:
            f["missing"].append("Windows event log source was unavailable; event evidence may be incomplete.")
    # Suppress findings explained by an active lower layer; keep their evidence on the cause.
    hosts = {}
    for f in found:
        if f["level"] in ("confirmed", "degraded", "insufficient", "recovering"):
            for k in f["absorbs"]:
                hosts.setdefault(tuple(k), f)
    kept = []
    for f in found:
        host = hosts.get(f["key"])
        if host is not None and host is not f and f["level"] not in ("recovered", "unresolved"):
            for e in f.get("evidence", [])[:2]:
                if len(host["evidence"]) < 10:
                    host["evidence"].append(e)
            continue
        kept.append(f)
    return kept + closures(eng, now, kept)
