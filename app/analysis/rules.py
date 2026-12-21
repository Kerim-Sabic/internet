"""Findings from engine state: link, address, VPN, Wi-Fi, equipment and monitor faults.

Probe-based layers (gateway, internet, shared WAN, DNS, TLS, devices) are in netrules.
Every finding says what it rests on (evidence), what argues against it (contradictions)
and what is not known (missing). Confidence is categorical, never a percentage.
"""
from __future__ import annotations

from .common import (CONF_CONFIRMED, CONF_STRONG, CONF_WEAK, CONF_PLAUSIBLE, CONF_UNKNOWN, details,
                     fmt_s, ts)

PATH_BS = {"Ethernet": "Ethernetu", "Wi-Fi": "Wi-Fi mreži", "System": "sistemu"}
PATH_DOMAIN = {"Ethernet": "ethernet", "Wi-Fi": "wifi"}
LINK_RECOVER = 3
POWER_CATS = ("power", "sleep", "resume", "hibernate", "shutdown", "standby_connectivity",
              "power_source", "boot", "unexpected_restart")
DHCP_CATS = ("dhcp", "dhcp_change", "dhcp_lease_lost", "dhcp_no_address", "dhcp_nack",
             "dhcp_renew_failed", "dhcp_address_conflict", "dhcp_autoconfig_failed")
LINK_EVENT_TEXT = {"driver_reset": "Windows recorded a network driver reset nearby.",
                   "dock": "Windows recorded a dock change nearby.",
                   "hotplug": "Windows recorded a device hot-plug nearby.",
                   "dock_removed": "The recorder saw the Ethernet adapter disappear (dock or USB adapter).",
                   "wlan_disconnected": "Windows WLAN service recorded a disconnection.",
                   "wlan_auth_failed": "Windows recorded a Wi-Fi authentication failure.",
                   "wlan_association_failed": "Windows recorded a Wi-Fi association failure.",
                   "wlan_connect_failed": "Windows recorded a failed Wi-Fi connection attempt."}


def finding(key, domain, ftype, title, title_bs, paths, level, confidence, *, timing=None,
            evidence=(), missing=(), action="", next_test="", contradictions=None,
            alternatives=(), downtime=False, absorbs=(), extra=None) -> dict:
    return {"key": tuple(key), "domain": domain, "type": ftype, "title": title,
            "title_bs": title_bs, "paths": list(paths), "level": level, "confidence": confidence,
            "timing": timing or {}, "evidence": list(evidence), "missing": list(missing),
            "action": action, "next_test": next_test,
            "contradictions": list(contradictions) if contradictions is not None else [],
            "alternatives": list(alternatives), "downtime": downtime, "absorbs": list(absorbs),
            "extra": extra or {}}


def below(path: str, eng=None) -> list[tuple]:
    """Keys of layers a lower-layer finding on this path explains."""
    keys = [("gateway", path), ("internet", path), ("dns", path), ("loss", path), ("dhcp", path)]
    if eng is not None:
        from .netrules import sub_keys
        keys += sub_keys(eng, path)
    return keys


# ---------------------------------------------------------------- monitor
def clock_finding(prev: int, now: int) -> dict:
    step = now - prev
    return finding(("monitor", "clock"), "monitoring", "clock_step", "System clock adjusted",
                   "Sistemski sat je pomjeren", ["System"], "insufficient", CONF_CONFIRMED,
                   evidence=[f"Wall clock moved {fmt_s(abs(step))} {'back' if step < 0 else 'forward'}"
                             " between analysis batches."],
                   missing=["Durations spanning the adjustment are not trusted."],
                   action="Check Windows time synchronisation if this repeats.")


def gap_finding(eng, s: dict, a: int, b: int) -> dict:
    d = details(s)
    reason = str(d.get("category") or d.get("reason") or "gap")
    power = eng.recent_events(a - 120_000, b + 120_000, POWER_CATS)
    if reason == "clock_adjustment":
        title, bs, ftype = "System clock adjusted", "Sistemski sat je pomjeren", "clock_step"
    elif reason == "recording_resumed":
        title, bs, ftype = ("Recording was stopped — not monitored",
                            "Snimanje je bilo zaustavljeno — bez nadzora", "not_recording")
    elif reason in ("worker_error", "interface_discovery_error"):
        title, bs, ftype = ({"worker_error": "Probe worker error",
                             "interface_discovery_error": "Adapter discovery failed"}[reason],
                            {"worker_error": "Greška radnika za provjere",
                             "interface_discovery_error": "Otkrivanje adaptera nije uspjelo"}[reason],
                            "monitor_fault")
    elif power:
        title, bs, ftype = ("Computer sleep or power change — monitoring gap",
                            "Spavanje ili promjena napajanja računara — prekid nadzora", "power")
    elif reason == "restart":
        title, bs, ftype = ("Recorder restarted — monitoring gap",
                            "Snimanje ponovo pokrenuto — prekid nadzora", "restart")
    elif reason in ("scheduler_stall", "scheduler_overrun"):
        title, bs, ftype = "Monitoring stalled", "Nadzor je zastao", "stall"
    else:
        title, bs, ftype = ("Monitoring gap — network state unknown",
                            "Prekid nadzora — stanje mreže nepoznato", "gap")
    if b > a:
        ev = [f"Monitor recorded '{reason}'; about {fmt_s(b - a)} was not observed."]
    else:
        ev = [f"Monitor recorded '{reason}' at this time (point marker, no unobserved span)."]
    if reason == "clock_adjustment":
        wall, mono = d.get("wall_delta_ms"), d.get("monotonic_delta_ms")
        if isinstance(wall, (int, float)) and isinstance(mono, (int, float)):
            step = wall - mono
            ev.append(f"Wall clock moved {fmt_s(abs(step))} {'forward' if step > 0 else 'back'} while "
                      f"{fmt_s(mono)} passed on the monotonic clock.")
    if eng.recent_events(a - 120_000, b + 120_000, ("clock", "clock_sync", "timezone")):
        ev.append("Windows recorded a clock change near the gap.")
    if power:
        ev.append("Windows power events were recorded near the gap.")
    if eng.health and eng.health[-1][2].get("ac") is False:
        ev.append("The computer was running on battery at the last health check.")
    return finding(("monitor", ftype), "power" if ftype == "power" else "monitoring", ftype,
                   title, bs, ["System"], "insufficient", CONF_CONFIRMED, evidence=ev,
                   missing=["Network state during the gap is unknown; it is not counted as "
                            "downtime or uptime."],
                   action="Keep the laptop awake and on mains power while recording." if power
                   else "Review Monitoring health if gaps repeat.",
                   timing={"first_failure_ms": a, "last_failure_ms": b},
                   extra={"unknown_ms": max(0, b - a), "gap_reason": reason})


def _pct(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def monitor_findings(eng, now: int) -> list[dict]:
    out = []
    if eng.last_sample_t is not None and now - eng.last_sample_t > eng.stall_ms:
        out.append(finding(("monitor", "stall_live"), "monitoring", "stall",
                           "Monitoring stalled — no new observations", "Nadzor je zastao — nema novih mjerenja",
                           ["System"], "insufficient", CONF_CONFIRMED,
                           timing={"first_failure_ms": eng.last_sample_t, "last_failure_ms": now},
                           evidence=[f"No observation for {fmt_s(now - eng.last_sample_t)}."],
                           missing=["Network state is unknown until observations resume."],
                           action="Check that recording is running and the computer is awake."))
    busy = [t for t in eng.busy if now - t <= 60_000]
    if len(busy) >= 6:
        out.append(finding(("monitor", "busy"), "monitoring", "workers_busy",
                           "Checks delayed — probe workers busy", "Provjere kasne — zauzeti radnici",
                           ["System"], "insufficient", CONF_CONFIRMED,
                           timing={"first_failure_ms": busy[0], "last_failure_ms": busy[-1]},
                           evidence=[f"{len(busy)} checks in the last minute were skipped (previous "
                                     "check still running) or started more than 2 s late."],
                           missing=["Skipped checks are unknown time, not failures."],
                           action="Reduce other load on the computer or the number of devices."))
    load = [h for h in eng.health if now - h[0] <= 60_000][-3:]
    hot = [h for h in load if (_pct(h[2].get("cpu")) or 0) >= 90 or (_pct(h[2].get("memory")) or 0) >= 95]
    if len(load) == 3 and len(hot) == 3:
        out.append(finding(("monitor", "load"), "monitoring", "computer_load",
                           "Monitoring computer heavily loaded", "Računar za nadzor je jako opterećen",
                           ["System"], "insufficient", CONF_CONFIRMED,
                           timing={"first_failure_ms": hot[0][0], "last_failure_ms": hot[-1][0]},
                           evidence=["Last three health checks: CPU " +
                                     ", ".join(f"{_pct(h[2].get('cpu')) or 0:.0f}%" for h in hot) +
                                     "; memory " +
                                     ", ".join(f"{_pct(h[2].get('memory')) or 0:.0f}%" for h in hot) + "."],
                           missing=["Probe timing and measured latency may be affected by this "
                                    "computer, not the network."],
                           action="Close heavy programs on the monitoring computer."))
    bad = [h for h in eng.health if h[1] not in ("SUCCESS", None) and now - h[0] <= 60_000]
    if bad:
        out.append(finding(("monitor", "health"), "monitoring", "monitor_health",
                           "Monitor health problem", "Problem sa radom nadzora", ["System"],
                           "insufficient", CONF_CONFIRMED,
                           timing={"first_failure_ms": bad[0][0], "last_failure_ms": bad[-1][0]},
                           evidence=[f"Health check reported {bad[-1][1]}."],
                           action="Open Monitoring health."))
    return out


# ---------------------------------------------------------------- link layer
def link_findings(eng, now: int) -> list[dict]:
    out = []
    eth = eng.links["Ethernet"]
    for path, L in eng.links.items():
        dom = PATH_DOMAIN[path]
        pbs = PATH_BS[path]
        # Disconnection only counts after the adapter was seen up in this session.
        if L.ever_up and (L.up is False or (L.episode and L.up_run < LINK_RECOVER)):
            if L.up is False and L.episode is None:
                L.episode = {"last_healthy_ms": L.last_up_t, "first_failure_ms": L.down_t,
                             "confirmed_ms": L.down_t, "site": L.last_good_site,
                             "dock": path == "Ethernet" and L.absent}
            ep = L.episode
            if L.up is False:
                ep["last_failure_ms"] = L.last_t
                ep["dock"] = ep["dock"] or (path == "Ethernet" and L.absent)
                level = "confirmed"
                tm = dict(ep)
            else:
                level = "recovering"
                tm = dict(ep, first_recovery_ms=L.up_t)
            power = eng.recent_events((ep["first_failure_ms"] or now) - 120_000, now, POWER_CATS)
            wired = (path == "Wi-Fi" and eth.up and
                     eng.recent_events((ep["first_failure_ms"] or now) - 10_000, now,
                                       ("wifi_disconnected_while_wired",)))
            ev = [f"Windows reported the {path} adapter "
                  f"{'removed' if L.absent else 'disconnected'} at observation time."]
            missing, alts = [], []
            if ep["dock"]:
                ftype, title, bs = ("dock_removed", "Ethernet adapter or dock disconnected",
                                    "Ethernet adapter ili priključna stanica isključeni")
                action = "Check the dock or USB Ethernet adapter connection and its power."
                alts.append("Cable or switch port fault behind the dock.")
            elif power:
                ftype, title, bs = (f"{dom}_power", f"{path} down around a power or sleep change",
                                    f"Veza na {pbs} prekinuta oko promjene napajanja")
                action = "Keep the computer on mains power with sleep disabled while recording."
                ev.append("Windows power events were recorded nearby.")
            elif wired:
                ftype, title, bs = ("wifi_released", "Wi-Fi disconnected while wired was up",
                                    "Wi-Fi prekinut dok je žičana veza aktivna")
                action = "Windows may release Wi-Fi when a cable is connected. Check adapter policy."
                level = "insufficient" if level == "confirmed" else level
            else:
                ftype = f"{dom}_link_loss"
                title = "Ethernet link lost" if path == "Ethernet" else "Wi-Fi disconnected"
                bs = "Ethernet veza izgubljena" if path == "Ethernet" else "Wi-Fi veza prekinuta"
                action = ("Check the cable, the dock and the switch port lights." if path == "Ethernet"
                          else "Check the access point and signal near the computer.")
                alts.append("Cable or connector fault." if path == "Ethernet" else
                            "Access point restart or radio interference.")
            for _, cat, _, _ in eng.recent_events((ep["first_failure_ms"] or now) - 30_000,
                                                  (ep["first_failure_ms"] or now) + 30_000,
                                                  tuple(LINK_EVENT_TEXT)):
                if LINK_EVENT_TEXT[cat] not in ev:
                    ev.append(LINK_EVENT_TEXT[cat])
            if path == "Wi-Fi" and eng.wifi["roams"] and \
                    abs(eng.wifi["roams"][-1] - (ep["first_failure_ms"] or 0)) <= 10_000:
                ev.append("An access point change (roam) happened within 10 s of the drop.")
            if not ep.get("site"):
                missing.append("Adapter was not on the confirmed restaurant network; "
                               "not counted as restaurant downtime.")
            if L.up_run and level == "recovering":
                ev.append(f"Link up again for {L.up_run} observation(s); waiting for stability.")
            out.append(finding(("link", path), dom, ftype, title, bs, [path], level,
                               CONF_CONFIRMED if level != "insufficient" else CONF_WEAK,
                               timing=tm, evidence=ev, missing=missing, action=action,
                               next_test="Watch the link state after reseating the connector.",
                               alternatives=alts, downtime=bool(ep.get("site")) and level != "insufficient",
                               absorbs=below(path, eng), contradictions=[],
                               extra={"site_excluded": not ep.get("site")}))
        elif L.up and L.episode is not None and L.up_run >= LINK_RECOVER:
            ep = L.episode
            L.episode = None
            out.append(finding(("link", path), dom, f"{dom}_link_loss", "", "", [path], "recovered",
                               CONF_CONFIRMED, timing=dict(ep, first_recovery_ms=L.up_t,
                                                           recovered_ms=L.last_t),
                               evidence=[f"Link stable again for {L.up_run} observations."]))
        if L.up and L.addr_bad_run >= 2:
            tm = {"first_failure_ms": L.addr_bad_t, "confirmed_ms": L.addr_bad_t,
                  "last_failure_ms": L.last_t}
            if L.site_state == "NO_GATEWAY":
                ftype, title, bs = "no_gateway", f"No default gateway on {path}", f"Nema gatewaya na {pbs}"
            else:
                ftype, title, bs = ("dhcp", f"DHCP: no valid address on {path}",
                                    f"DHCP: nema ispravne adrese na {pbs}")
            ev = [f"Adapter state {L.site_state or 'self-assigned'} for {L.addr_bad_run} observations."]
            dhcp_ev = eng.recent_events(now - 300_000, now, DHCP_CATS)
            if dhcp_ev:
                ev.append("Windows DHCP events were recorded in the last 5 minutes.")
            out.append(finding(("dhcp", path), "lan", ftype, title, bs, [path],
                               "confirmed" if L.had_address else "degraded",
                               CONF_CONFIRMED if L.had_address else CONF_PLAUSIBLE, timing=tm,
                               evidence=ev,
                               missing=[] if L.had_address else
                               ["No valid address was seen earlier in this session."],
                               action="Check the router's DHCP service and address pool.",
                               next_test="Renew the address and watch for a private address.",
                               downtime=bool(L.had_address and L.last_good_site),
                               absorbs=below(path, eng)[:3] + below(path, eng)[5:]))
        if L.up and L.vpn:
            out.append(finding(("vpn", path), "system", "vpn", f"VPN may affect measurements on {path}",
                               f"VPN može uticati na mjerenja na {pbs}", [path], "insufficient",
                               CONF_PLAUSIBLE, evidence=["Adapter reports an active VPN or route interference."],
                               missing=["Probe routes may not represent the restaurant network."],
                               action="Disconnect the VPN on the monitoring computer.",
                               timing={"first_failure_ms": L.last_t}))
        if L.up and L.speed and L.max_speed and L.max_speed >= 1000 and L.speed <= 100:
            out.append(finding(("speed", path), dom, "speed_reduction",
                               f"Link speed reduced on {path}", f"Brzina veze smanjena na {pbs}",
                               [path], "degraded", CONF_CONFIRMED,
                               evidence=[f"Negotiated {L.speed:.0f} Mb/s after {L.max_speed:.0f} Mb/s "
                                         "earlier in this session."],
                               alternatives=["Damaged cable pair or connector.", "Switch port limit."],
                               action="Replace or reseat the patch cable; check switch port settings.",
                               timing={"first_failure_ms": L.last_t}))
    return out


def event_findings(eng, now: int) -> list[dict]:
    """Windows-reported local conditions that affect measurements or the LAN."""
    out = []
    conflict = eng.recent_events(now - 600_000, now, ("address_conflict", "dhcp_address_conflict"))
    if conflict:
        out.append(finding(("lan_conflict",), "lan", "address_conflict",
                           "IP address conflict reported by Windows",
                           "Windows je prijavio konflikt IP adrese", ["System"], "degraded",
                           CONF_CONFIRMED, timing={"first_failure_ms": conflict[0][0]},
                           evidence=[f"{len(conflict)} address conflict event(s) in the last 10 minutes."],
                           action="Find the duplicate address; check static addresses against the DHCP pool."))
    ports = eng.recent_events(now - 600_000, now, ("port_exhaustion",))
    if ports:
        out.append(finding(("monitor", "ports"), "monitoring", "port_exhaustion",
                           "Local TCP port exhaustion on the monitoring computer",
                           "Iscrpljeni lokalni TCP portovi na računaru za nadzor", ["System"],
                           "insufficient", CONF_CONFIRMED, timing={"first_failure_ms": ports[0][0]},
                           evidence=["Windows reported ephemeral port exhaustion."],
                           missing=["Connection failures during this period may be caused by this "
                                    "computer, not the network."],
                           action="Close programs holding many connections, or restart the computer."))
    return out


def wifi_findings(eng, now: int) -> list[dict]:
    out = []
    w = eng.wifi
    L = eng.links["Wi-Fi"]
    recent = [r for t, r in w["rssi"] if now - t <= 60_000]
    if not L.up or not recent:
        # Readings stopped: the end of a weak-signal period was not observed.
        return _reading_closure(eng, ("signal", "Wi-Fi"), None, True)
    tail = recent[-3:]
    if len(tail) == 3 and all(r <= -75 for r in tail):
        out.append(finding(("signal", "Wi-Fi"), "wifi", "weak_signal", "Weak Wi-Fi signal",
                           "Slab Wi-Fi signal", ["Wi-Fi"], "degraded", CONF_CONFIRMED,
                           evidence=[f"Last three readings {', '.join(f'{r:.0f}' for r in tail)} dBm."],
                           action="Move the access point or computer, or add coverage.",
                           timing={"first_failure_ms": w["rssi"][-3][0]}))
    roams = [t for t in w["roams"] if now - t <= 300_000]
    if len(roams) >= 4:
        out.append(finding(("roam_storm", "Wi-Fi"), "wifi", "roam_storm",
                           "Frequent Wi-Fi access point changes",
                           "Česte promjene Wi-Fi pristupne tačke", ["Wi-Fi"], "degraded",
                           CONF_CONFIRMED, evidence=[f"{len(roams)} roams in 5 minutes."],
                           action="Check access point placement and transmit power.",
                           timing={"first_failure_ms": roams[0]}))
    return out


def counter_findings(eng, now: int) -> list[dict]:
    out = []
    for path, q in eng.counters.items():
        rows = [r for r in q if now - r[0] <= 120_000][-3:]
        if not rows:
            out += _reading_closure(eng, ("interface", path), None, True)
            continue
        bad = [r for r in rows if r[1] > 0]
        if len(bad) >= 2:
            out.append(finding(("interface", path), PATH_DOMAIN[path], "interface_errors",
                               f"Interface errors rising on {path}",
                               f"Greške na mrežnom adapteru ({path})", [path], "degraded",
                               CONF_CONFIRMED,
                               evidence=[f"{sum(r[1] for r in bad)} errors in {len(bad)} of the last "
                                         f"{len(rows)} counter readings."],
                               alternatives=["Cable or connector fault.", "Duplex mismatch."],
                               action="Reseat or replace the cable and check the switch port.",
                               timing={"first_failure_ms": bad[0][0]}))
    return out


READING_TTL = 1_800_000


def _reading_closure(eng, key: tuple, newer_clear_t, stale: bool) -> list[dict]:
    """Hardware readings are periodic observations: recovery needs a newer clear reading;
    a reading that merely ages out ends the incident as unresolved, never as recovered."""
    if key not in eng.book.open:
        return []
    if newer_clear_t is not None:
        return [{"key": key, "level": "recovered", "paths": [],
                 "timing": {"first_recovery_ms": newer_clear_t, "recovered_ms": newer_clear_t},
                 "evidence": ["A later reading no longer shows the condition."]}]
    if stale:
        return [{"key": key, "level": "unresolved", "paths": [], "timing": {},
                 "missing": ["No newer reading; the end of this condition was not observed."]}]
    return []


def equipment_findings(eng, now: int, eth_trouble: list) -> list[dict]:
    """Switch and router readings are reported strictly as what was observed in a reading.

    They never add downtime by themselves and never absorb probe-based incidents; outage time
    comes only from the monitor's own verified checks.
    """
    out = []
    for port, q in sorted(eng.switch.items()):
        t, delta, link = q[-1]
        key = ("switch", port)
        if not delta or delta <= 0:
            clear_t = t if delta == 0 else None
            out += _reading_closure(eng, key, clear_t, now - t > READING_TTL)
            continue
        if now - t > READING_TTL:
            out += _reading_closure(eng, key, None, True)
            continue
        near = [x for x in eth_trouble if abs(x - t) <= 600_000]
        conf = CONF_PLAUSIBLE if near else CONF_WEAK
        if not near and delta < 10:
            continue
        ev = [f"Reading {fmt_s(now - t)} ago: port {port} showed {delta} more bad packets than the "
              "previous reading."]
        if near:
            ev.append("Ethernet loss or link changes were observed within 10 minutes of that reading "
                      "(time coincidence only).")
        out.append(finding(key, "switch", "switch_port_errors",
                           f"Switch port {port} bad packets" + (" near Ethernet trouble" if near else ""),
                           f"Loši paketi na portu sviča {port}", ["Ethernet"], "degraded", conf,
                           evidence=ev, missing=["Exact error times are unknown; readings are periodic.",
                                                 "Port-to-adapter mapping is not verified by the monitor.",
                                                 "Bad packet counts are not a CRC rate or a cause."],
                           action="Check the patch lead and connectors on that port.",
                           timing={"first_failure_ms": t, "last_failure_ms": t},
                           downtime=False, extra={"port": port, "link": link}))
    if eng.router:
        t, los, wan = eng.router[-1]
        key = ("optical",)
        if los is True and now - t <= READING_TTL:
            first = min((r[0] for r in eng.router if r[1] is True), default=t)
            ev = [f"Router reading {fmt_s(now - t)} ago shows the LOS indicator active."]
            if wan in ("down", "disconnected"):
                ev.append("The same reading shows the WAN disconnected.")
            out.append(finding(key, "router", "optical_loss",
                               "Router reading shows optical signal loss (LOS)",
                               "Očitanje rutera pokazuje gubitak optičkog signala (LOS)",
                               ["System"], "confirmed", CONF_CONFIRMED,
                               timing={"first_failure_ms": first, "confirmed_ms": first,
                                       "last_failure_ms": t},
                               evidence=ev,
                               missing=["Only the reading times are known, not when LOS began or ended.",
                                        "The fibre fault location (inside or outside the site) is not known."],
                               alternatives=["Fibre patch or connector at the router.",
                                             "Fibre fault outside the site (not proven)."],
                               action="Check the fibre patch at the router; if LOS persists, report it to "
                                      "the provider with the reading times.",
                               downtime=False))
        else:
            clear_t = t if los is False else None
            out += _reading_closure(eng, key, clear_t, now - t > READING_TTL or los is None)
    return out
