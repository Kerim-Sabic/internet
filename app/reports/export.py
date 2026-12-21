"""Sanitized machine-readable exports: CSV, JSON and ZIP.

Design: nothing is copied from the database into an export. Every exported table has a fixed
schema; every cell is coerced to int / float / bool / timestamp or to a value from a fixed
enumeration (anything else becomes "other" or empty). There are no free-text columns, so staff
notes, incident titles, site and device names, SSID/BSSID, addresses, GUIDs, tokens and similar
cannot be written. Target addresses are kept only for a fixed list of well-known public
anycast resolvers; all others become pseudonyms such as "tcp-2".

A second, independent guard then scans the produced bytes for e-mail addresses, MAC addresses,
GUIDs, long hex identifiers, IPv4/IPv6 literals outside the allowlist, URLs, secret-like words,
spreadsheet formula prefixes, and every free-text string seen in the source data ("taint").
Any hit aborts the export (no file is left behind).
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import zipfile
from pathlib import Path
from typing import Any, Iterable

from . import collect
from .build import Ctx, bucket_acc, buckets
from .collect import HOUR, MINUTE, PATHS
from .text import STRINGS

try:
    from app.settings import CHANGES as _CHANGES, ROLES as _ROLES, STAFF as _STAFF
except Exception:   # settings module is optional for this package
    _CHANGES, _ROLES, _STAFF = (), (), ()

FORMAT = "vera-noc-sanitized/1"
MS_MAX = 4_102_444_800_000   # 2100-01-01

PUBLIC_TARGETS = frozenset((
    "1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4", "9.9.9.9", "149.112.112.112",
    "208.67.222.222", "208.67.220.220", "2606:4700:4700::1111", "2606:4700:4700::1001",
    "2001:4860:4860::8888", "2001:4860:4860::8844", "2620:fe::fe", "2620:fe::9", "multi"))

E_PATH = ("Ethernet", "Wi-Fi", "System", "both")
E_KIND = ("internet", "service", "gateway", "tcp", "dns", "system_dns", "https", "device", "link",
          "wifi", "counters", "health", "event", "gap", "switch", "router", "tcp6")
E_GW = ("answered", "failed", "unknown")
E_OTHER = ("up", "down", "mixed", "nodata")
E_DOMAIN = ("internet", "isp", "wan", "gateway", "lan", "local", "dns", "https", "wifi", "ethernet",
            "device", "pos", "printer", "switch", "router", "system", "monitoring", "power",
            "vpn","dhcp","driver","optical","dock","other")
E_STATUS = ("open", "active", "ongoing", "suspected", "confirmed", "resolved", "closed", "recovered",
            "observing","degraded","confirmed failure","recovering","insufficient evidence",
            "healthy","other")
E_CONF = ("confirmed", "strongly supported", "plausible", "weak evidence", "high", "medium", "low",
          "likely", "possible", "suspected", "unknown", "other")
E_LINK = ("up", "down", "disabled", "unknown", "other")
E_WAN = ("up", "down", "connected", "disconnected", "unknown", "other")
E_DUPLEX = ("full", "half")
E_ROLE = tuple(dict.fromkeys(tuple(_ROLES) + ("POS", "Printer", "AP", "Server", "Other")))
E_STAFF = tuple(dict.fromkeys(tuple(_STAFF) + ("Other", "other")))
E_CHANGE = tuple(dict.fromkeys(tuple(_CHANGES) + ("other",)))
E_PROVIDER = ("Microsoft-Windows-WLAN-AutoConfig", "Microsoft-Windows-NetworkProfile",
              "Microsoft-Windows-Dhcp-Client", "Microsoft-Windows-Dhcpv6-Client",
              "Microsoft-Windows-DNS-Client", "Tcpip", "NDIS", "Microsoft-Windows-NDIS",
              "Microsoft-Windows-Kernel-Power", "Microsoft-Windows-Kernel-General",
              "Microsoft-Windows-Power-Troubleshooter", "Microsoft-Windows-NCSI",
              "Microsoft-Windows-Iphlpsvc", "EventLog", "other")
E_EVCAT = ("link", "wlan", "wifi", "dhcp", "dns", "ndis", "tcpip", "power", "driver", "network",
           "profile", "ncsi", "system", "other")
E_LIMIT = tuple(k[2:] for k in STRINGS if k.startswith("l."))
E_SITEFLAG = ("confirmed", "unconfirmed", "outside", "unknown")
E_RADIO = ("window_start_ms", "window_end_ms", "quality_min_pct_period", "quality_max_pct_period",
           "access_point_changes_period_minutes", "samples", "rssi_min_dbm", "rssi_avg_dbm", "rssi_max_dbm", "quality_avg_pct",
           "rx_mbps_avg", "tx_mbps_avg", "channel", "band_ghz", "access_point_changes")
E_METRIC = ("availability_pct", "coverage_pct", "downtime_ms", "gateway_latency_avg_ms",
            "gateway_loss_pct", "tcp_latency_avg_ms", "dns_latency_avg_ms")
E_SITE = ("period_ms", "service_availability_pct", "service_down_ms", "both_paths_down_ms", "trading_downtime_ms", "incidents", "incidents_open",
          "interruptions", "isp_candidates", "local_gateway_failures", "staff_reports", "changes",
          "windows_events", "excerpt_rows")
E_REPORT = ("management", "technical", "hourly", "weekly", "incident", "isp", "intervention", "staff")

INT, FLOAT, BOOL, MS = "int", "float", "bool", "ms"


def enum(*values):
    return ("enum", tuple(values))


SCHEMAS: dict[str, list[tuple[str, Any]]] = {
    "summary": [("path", ("enum", E_PATH)), ("availability_pct", FLOAT), ("coverage_pct", FLOAT),
                ("downtime_ms", INT), ("unknown_ms", INT), ("outside_ms", INT), ("trading_downtime_ms", INT),
                ("interruptions", INT), ("gateway_latency_avg_ms", FLOAT), ("gateway_loss_pct", FLOAT),
                ("tcp_latency_avg_ms", FLOAT), ("tcp_fail_pct", FLOAT), ("dns_latency_avg_ms", FLOAT),
                ("dns_fail_pct", FLOAT), ("https_latency_avg_ms", FLOAT), ("https_fail_pct", FLOAT)],
    "site": [("metric", ("enum", E_SITE)), ("value", FLOAT)],
    "incidents": [("seq", INT), ("domain", ("enum", E_DOMAIN)), ("status", ("enum", E_STATUS)),
                  ("confidence", ("enum", E_CONF)), ("start_ms", MS), ("end_ms", MS),
                  ("duration_ms", INT), ("ethernet", BOOL), ("wifi", BOOL)],
    "interruptions": [("seq", INT), ("path", ("enum", E_PATH)), ("start_ms", MS), ("end_ms", MS),
                      ("duration_ms", INT), ("precise", BOOL), ("failed_checks", INT),
                      ("gateway", ("enum", E_GW)), ("gateway_ok", INT), ("gateway_failed", INT),
                      ("direct_targets", INT), ("direct_failed_targets", INT),
                      ("dns_targets", INT), ("dns_failed_targets", INT), ("https_ok", INT),
                      ("https_failed", INT), ("other_path", ("enum", E_OTHER)), ("wan_los", BOOL),
                      ("wan_state", ("enum", E_WAN)), ("site", ("enum", E_SITEFLAG)),
                      ("isp_candidate", BOOL)],
    "hourly": [("hour_ms", MS), ("path", ("enum", E_PATH)), ("kind", ("enum", E_KIND)), ("checks", INT),
               ("ok", INT), ("failed", INT), ("unknown", INT), ("latency_avg_ms", FLOAT),
               ("latency_max_ms", FLOAT), ("up_ms", INT), ("down_ms", INT), ("observed_ms", INT),
               ("loss_pct", FLOAT)],
    "daily": [("day_ms", MS), ("path", ("enum", E_PATH)), ("availability_pct", FLOAT),
              ("coverage_pct", FLOAT), ("downtime_ms", INT), ("gateway_latency_avg_ms", FLOAT)],
    "targets": [("path", ("enum", E_PATH)), ("kind", ("enum", E_KIND)), ("target", "target"),
                ("checks", INT), ("ok", INT), ("failed", INT), ("unknown", INT), ("success_pct", FLOAT),
                ("latency_avg_ms", FLOAT), ("latency_min_ms", FLOAT), ("latency_max_ms", FLOAT),
                ("timeouts", INT)],
    "gaps": [("path", ("enum", E_PATH)), ("start_ms", MS), ("end_ms", MS), ("duration_ms", INT)],
    "events": [("hour_ms", MS), ("provider", ("enum", E_PROVIDER)), ("event_id", INT),
               ("category", ("enum", E_EVCAT)), ("count", INT)],
    "health": [("hour_ms", MS), ("path", ("enum", E_PATH)), ("ok", INT), ("failed", INT),
               ("unknown", INT)],
    "adapters": [("path", ("enum", E_PATH)), ("errors_period", INT), ("window_start_ms", MS),
                 ("window_end_ms", MS), ("speed_mbps", FLOAT), ("duplex", ("enum", E_DUPLEX)),
                 ("rx_errors", INT), ("tx_errors", INT), ("rx_discards", INT), ("tx_discards", INT)],
    "radio": [("metric", ("enum", E_RADIO)), ("value", FLOAT)],
    "switch": [("ts_ms", MS), ("port", INT), ("link", ("enum", E_LINK)), ("error_delta", INT)],
    "router": [("ts_ms", MS), ("los", BOOL), ("wan", ("enum", E_WAN))],
    "staff": [("ts_ms", MS), ("category", ("enum", E_STAFF)),
              ("ethernet_internet_ok", INT), ("ethernet_internet_failed", INT),
              ("ethernet_gateway_ok", INT), ("ethernet_gateway_failed", INT), ("ethernet_gap_ms", INT),
              ("wifi_internet_ok", INT), ("wifi_internet_failed", INT),
              ("wifi_gateway_ok", INT), ("wifi_gateway_failed", INT), ("wifi_gap_ms", INT),
              ("pos_ok", INT), ("pos_failed", INT), ("printer_ok", INT), ("printer_failed", INT),
              ("ethernet_outside", BOOL), ("wifi_outside", BOOL), ("reconstructed", BOOL)],
    "changes": [("seq", INT), ("ts_ms", MS), ("category", ("enum", E_CHANGE))],
    "intervention": [("change_seq", INT), ("path", ("enum", E_PATH)), ("metric", ("enum", E_METRIC)),
                     ("before", FLOAT), ("after", FLOAT), ("window_ms", INT)],
    "excerpt_minutes": [("minute_ms", MS), ("path", ("enum", E_PATH)), ("kind", ("enum", E_KIND)),
                        ("checks", INT), ("ok", INT), ("failed", INT), ("unknown", INT),
                        ("latency_avg_ms", FLOAT), ("up_ms", INT), ("down_ms", INT)],
    "limitations": [("code", ("enum", E_LIMIT)), ("value", FLOAT)],
}

PRIMARY = {"management": "summary", "technical": "targets", "hourly": "hourly", "weekly": "daily",
           "incident": "incidents", "isp": "interruptions", "intervention": "intervention",
           "staff": "staff"}
MAX_EXCERPT_ROWS = 20_000
EXCERPT_PAD = 10 * MINUTE


class SanitizeError(RuntimeError):
    pass


# ---------------------------------------------------------------------------------------
# coercion
# ---------------------------------------------------------------------------------------

def _int(v) -> int | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int):
        return v if abs(v) < 2 ** 53 else None
    if isinstance(v, float) and math.isfinite(v) and abs(v) < 2 ** 53:
        return int(round(v))
    return None


def _float(v) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)) and math.isfinite(float(v)) and abs(v) < 1e15:
        r = round(float(v), 3)
        return 0.0 if r == 0 else r
    return None


def coerce(kind, v, targets: "Targets | None" = None):
    if kind == INT:
        return _int(v)
    if kind == FLOAT:
        return _float(v)
    if kind == BOOL:
        return v if isinstance(v, bool) else None
    if kind == MS:
        i = _int(v)
        return i if i is not None and 0 <= i <= MS_MAX else None
    if kind == "target":
        return targets.alias(v) if targets is not None else None
    if isinstance(kind, tuple) and kind[0] == "enum":
        allowed = kind[1]
        if isinstance(v, str):
            if v in allowed:
                return v
            low = re.sub(r"[\s_\-]+", "", v.lower())
            for a in allowed:
                if re.sub(r"[\s_\-]+", "", a.lower()) == low:
                    return a
        return "other" if "other" in allowed else None
    raise SanitizeError(f"unknown column type {kind!r}")


class Targets:
    """Keeps well-known public resolver literals; everything else becomes '<kind>-<n>'."""

    def __init__(self):
        self.map: dict[tuple[str, str], str] = {}
        self.counts: dict[str, int] = {}

    def register(self, kind: str, target: str) -> str:
        t = str(target)
        bare = t
        m = re.fullmatch(r"(\d{1,3}(?:\.\d{1,3}){3}):\d{1,5}", t) or re.fullmatch(r"\[([0-9A-Fa-f:]+)\]:\d{1,5}", t)
        if m:
            bare = m.group(1)
        if bare.lower() in PUBLIC_TARGETS:
            return bare.lower()
        key = (kind, t)
        if key not in self.map:
            k = kind if kind in E_KIND else "target"
            self.counts[k] = self.counts.get(k, 0) + 1
            self.map[key] = f"{k}-{self.counts[k]}"
        return self.map[key]

    def alias(self, v) -> str | None:
        if isinstance(v, tuple) and len(v) == 2:
            return self.register(*v)
        return None


def clean_rows(name: str, rows: Iterable[dict], targets: Targets) -> list[list]:
    schema = SCHEMAS[name]
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        out.append([coerce(kind, r.get(col), targets) for col, kind in schema])
    return out


# ---------------------------------------------------------------------------------------
# dataset
# ---------------------------------------------------------------------------------------

def dataset(c: Ctx, report: str, generated_ms: int) -> dict[str, list[list]]:
    sc = c.sc
    tg = Targets()
    raw: dict[str, list[dict]] = {}
    outs = sorted(c.all_outages(), key=lambda x: x.start_ms)
    raw["summary"] = []
    for p in PATHS:
        i = sc.internet(p)
        has = bool(i.rows)
        g, tc, dn, hs = (sc.acc(p, k) for k in ("gateway", "tcp", "dns", "https"))
        raw["summary"].append(dict(
            path=p, availability_pct=i.availability if has else None,
            coverage_pct=sc.coverage(p) if has else 0.0, downtime_ms=i.down_ms if has else None,
            unknown_ms=sc.unknown_ms(p), outside_ms=sc.outside_ms(p), trading_downtime_ms=sc.trading_down_ms(*c.trading, path=p) if has else None,
            interruptions=len(c.outages[p]), gateway_latency_avg_ms=g.latency, gateway_loss_pct=g.loss_pct,
            tcp_latency_avg_ms=tc.latency, tcp_fail_pct=tc.fail_pct, dns_latency_avg_ms=dn.latency,
            dns_fail_pct=dn.fail_pct, https_latency_avg_ms=hs.latency, https_fail_pct=hs.fail_pct))
    isp, _ = c.isp_intervals()
    raw["site"] = [dict(metric=k, value=v) for k, v in (
        ("period_ms", c.end - c.start),
        ("service_availability_pct", sc.service().availability if sc.service().rows else None),
        ("service_down_ms", sc.service().down_ms if sc.service().rows else None),
        ("both_paths_down_ms", sc.both_down_ms()),
        ("trading_downtime_ms", sc.trading_down_ms(*c.trading)), ("incidents", len(c.incidents)),
        ("incidents_open", sum(1 for i in c.incidents if i.get("end_ms") is None)),
        ("interruptions", len(outs)), ("isp_candidates", len(isp)),
        ("local_gateway_failures", len(c.local_intervals())), ("staff_reports", len(c.staff)),
        ("changes", len(c.changes)), ("windows_events", len(c.events())))]
    incs = c.incidents
    if report == "incident" and c.record_id:
        incs = [i for i in incs if str(i.get("id")) == str(c.record_id)]
    raw["incidents"] = [dict(seq=n + 1, domain=i.get("domain"), status=i.get("status"),
                             confidence=i.get("confidence"), start_ms=i.get("start_ms"), end_ms=i.get("end_ms"),
                             duration_ms=((i.get("end_ms") or min(c.now, c.end)) - i["start_ms"]),
                             ethernet="Ethernet" in (i.get("paths") or []), wifi="Wi-Fi" in (i.get("paths") or []))
                        for n, i in enumerate(incs)]
    rows = []
    for n, it in enumerate(outs):
        ev = it.evidence or {}
        g = ev.get("gateway") or {}
        gm = ev.get("gateway_minutes") or {}
        d = ev.get("direct") or {}
        dn = ev.get("dns") or {}
        hs = ev.get("https") or {}
        w = ev.get("wan") or {}
        rows.append(dict(seq=n + 1, path=it.path, start_ms=it.start_ms, end_ms=it.end_ms,
                         duration_ms=it.duration_ms, precise=it.precise, failed_checks=it.failed_checks,
                         gateway=ev.get("gateway_class"), gateway_ok=g.get("ok", gm.get("ok")),
                         gateway_failed=g.get("failed", gm.get("failed")), direct_targets=d.get("targets"),
                         direct_failed_targets=d.get("failed_targets"), dns_targets=dn.get("targets"),
                         dns_failed_targets=dn.get("failed_targets"), https_ok=hs.get("ok"),
                         https_failed=hs.get("failed"), other_path=ev.get("other_path"),
                         wan_los=w.get("los") if isinstance(w.get("los"), bool) else None,
                         wan_state=w.get("wan") if isinstance(w.get("wan"), str) else None,
                         site=ev.get("site"), isp_candidate=collect.isp_candidate(ev)))
    raw["interruptions"] = [r for r in rows if r["isp_candidate"]] if report == "isp" else rows
    raw["hourly"] = [dict(hour_ms=h, path=p, kind=k, checks=a.n, ok=a.ok, failed=a.failed, unknown=a.missing,
                          latency_avg_ms=a.latency, latency_max_ms=a.lat_max, up_ms=a.up_ms, down_ms=a.down_ms,
                          observed_ms=a.observed_ms, loss_pct=a.loss_pct)
                     for (h, p, k), a in sorted(sc.hourly.items()) if k in E_KIND and p in E_PATH]
    daily = []
    for s, e in buckets(c, "day"):
        for p in PATHS:
            a = bucket_acc(c, s, e, p, "internet")
            g = bucket_acc(c, s, e, p, "gateway")
            daily.append(dict(day_ms=s, path=p, availability_pct=a.availability if a.rows else None,
                              coverage_pct=sc.coverage(p, s, e) if a.rows else 0.0,
                              downtime_ms=a.down_ms if a.rows else None, gateway_latency_avg_ms=g.latency))
    raw["daily"] = daily
    raw["targets"] = [dict(path=p, kind=k, target=(k, tgt), checks=a.n, ok=a.ok, failed=a.failed,
                           unknown=a.missing, success_pct=a.success_pct, latency_avg_ms=a.latency,
                           latency_min_ms=a.lat_min, latency_max_ms=a.lat_max, timeouts=a.timeouts)
                      for (p, k, tgt), a in sorted(sc.totals.items()) if k in E_KIND and p in E_PATH]
    raw["gaps"] = [dict(path=p, start_ms=s, end_ms=e, duration_ms=e - s) for p in PATHS for s, e in sc.gaps(p)]
    ev_counts: dict[tuple, int] = {}
    for ev in c.events():
        key = ((ev["ts_ms"] // HOUR) * HOUR, ev["provider"], ev["event_id"], (ev["category"] or "").lower())
        ev_counts[key] = ev_counts.get(key, 0) + 1
    raw["events"] = [dict(hour_ms=h, provider=pr, event_id=i, category=cat, count=n)
                     for (h, pr, i, cat), n in sorted(ev_counts.items(), key=lambda kv: (kv[0][0], str(kv[0][1:])))]
    raw["health"] = [dict(hour_ms=h, path=p, ok=a.ok, failed=a.failed, unknown=a.missing)
                     for (h, p, k), a in sorted(sc.hourly.items()) if k == "health"]
    det = c.detail()
    ws, we = det["window"]
    errs = sc.aux.get("errors") or {}
    cnt = c.counters()
    raw["adapters"] = [dict(path=p, errors_period=errs.get(p), window_start_ms=ws, window_end_ms=we,
                            **({"speed_mbps": cnt[p]["speed_mbps"], "duplex": cnt[p]["duplex"],
                                **(cnt[p]["increase"] if cnt[p].get("counters") else {})}
                               if p in cnt else {}))
                       for p in PATHS if p in cnt or p in errs]
    r = c.radio()
    radio = []
    if sc.aux.get("q_min") is not None:
        radio += [dict(metric="quality_min_pct_period", value=sc.aux["q_min"]),
                  dict(metric="quality_max_pct_period", value=sc.aux["q_max"])]
    if sc.aux.get("bssid_minutes"):
        radio.append(dict(metric="access_point_changes_period_minutes", value=sc.aux["bssid_changes"]))
    if r["samples"]:
        radio += [dict(metric="window_start_ms", value=ws), dict(metric="window_end_ms", value=we)]
        radio += [dict(metric=m, value=v) for m, v in (
            ("samples", r["samples"]), ("rssi_min_dbm", r["rssi_min"]), ("rssi_avg_dbm", r["rssi_avg"]),
            ("rssi_max_dbm", r["rssi_max"]), ("quality_avg_pct", r["quality_avg"]),
            ("rx_mbps_avg", r["rx_mbps_avg"]), ("tx_mbps_avg", r["tx_mbps_avg"]),
            ("access_point_changes", r["roams"]))]
        radio += [dict(metric="channel", value=ch) for ch in r["channels"]]
        radio += [dict(metric="band_ghz", value=float(b)) for b in r["bands"] if re.fullmatch(r"\d(\.\d)?", b)]
    raw["radio"] = radio
    sw = []
    for rec in c.switch:
        d = rec["data"]
        ports = d.get("ports") if isinstance(d.get("ports"), list) else [d]
        for pd in ports[:64]:
            if isinstance(pd, dict) and _int(pd.get("port")) is not None and 0 <= pd["port"] < 10000:
                sw.append(dict(ts_ms=rec["ts_ms"], port=pd.get("port"), link=pd.get("link"),
                               error_delta=pd.get("error_delta")))
    raw["switch"] = sw
    raw["router"] = [dict(ts_ms=rec["ts_ms"], los=rec["data"].get("los"), wan=rec["data"].get("wan"))
                     for rec in c.router]
    staff = []
    wins = c.staff_windows()
    for rec, w in zip(c.staff, wins + [None] * (len(c.staff) - len(wins))):
        d = rec["data"]
        row = dict(ts_ms=rec["ts_ms"], category=d.get("category") or d.get("type") or d.get("issue"),
                   reconstructed=w is not None)
        if w is None:
            staff.append(row)
            continue
        row["ethernet_outside"] = bool((w.get("outside") or {}).get("Ethernet"))
        row["wifi_outside"] = bool((w.get("outside") or {}).get("Wi-Fi"))
        for p, pre in (("Ethernet", "ethernet"), ("Wi-Fi", "wifi")):
            cnt = w["counts"].get(p) or {}
            row[f"{pre}_internet_ok"], row[f"{pre}_internet_failed"] = (cnt.get("internet") or [None, None])[:2]
            row[f"{pre}_gateway_ok"], row[f"{pre}_gateway_failed"] = (cnt.get("gateway") or [None, None])[:2]
            row[f"{pre}_gap_ms"] = w["gaps"].get(p)
        dev: dict[str, list[int]] = {"pos": [0, 0], "printer": [0, 0]}
        seen = {"pos": False, "printer": False}
        for cnt in w["counts"].values():
            for key, x in cnt.items():
                if key.startswith("device:"):
                    role = key[7:].lower()
                    grp = "pos" if role == "pos" else "printer" if "printer" in role else None
                    if grp:
                        seen[grp] = True
                        dev[grp][0] += x[0]
                        dev[grp][1] += x[1]
        for grp in ("pos", "printer"):
            row[f"{grp}_ok"], row[f"{grp}_failed"] = (dev[grp] if seen[grp] else [None, None])
        staff.append(row)
    raw["staff"] = staff
    changes = c.changes
    if report == "intervention" and c.record_id:
        changes = [x for x in collect.records(c.db, "change", 0, 2 ** 62) if x["id"] == str(c.record_id)]
    raw["changes"] = [dict(seq=n + 1, ts_ms=x["ts_ms"],
                           category=x["data"].get("category") or x["data"].get("type")) for n, x in enumerate(changes)]
    iv = []
    if report == "intervention":
        for n, x in enumerate(changes[:8]):
            for m in _intervention_metrics(c, x["ts_ms"]):
                m["change_seq"] = n + 1
                iv.append(m)
    raw["intervention"] = iv
    raw["excerpt_minutes"] = excerpt(c, outs)
    raw["limitations"] = [dict(code=k[2:], value=kw.get("n")) for k, kw in sc.limits]
    return {name: clean_rows(name, raw.get(name, []), tg) for name in SCHEMAS}


def _intervention_metrics(c: Ctx, ts: int) -> list[dict]:
    got = c.compare(ts)
    if got is None:
        return []
    span, before, after = got
    out = []
    for p in PATHS:
        for metric, f in (
                ("availability_pct", lambda s: s.internet(p).availability if s.internet(p).rows else None),
                ("coverage_pct", lambda s: s.coverage(p) if s.internet(p).rows else 0.0),
                ("downtime_ms", lambda s: s.internet(p).down_ms if s.internet(p).rows else None),
                ("gateway_latency_avg_ms", lambda s: s.acc(p, "gateway").latency),
                ("gateway_loss_pct", lambda s: s.acc(p, "gateway").loss_pct),
                ("tcp_latency_avg_ms", lambda s: s.acc(p, "tcp").latency),
                ("dns_latency_avg_ms", lambda s: s.acc(p, "dns").latency)):
            out.append(dict(path=p, metric=metric, before=f(before), after=f(after), window_ms=span))
    return out


def excerpt(c: Ctx, outs) -> list[dict]:
    """Bounded high-resolution (per minute) excerpt around interruptions and incidents."""
    wins = [(it.start_ms - EXCERPT_PAD, (it.end_ms or it.last_fail_ms or it.start_ms) + EXCERPT_PAD) for it in outs]
    wins += [(i["start_ms"] - EXCERPT_PAD, (i.get("end_ms") or min(c.now, c.end)) + EXCERPT_PAD) for i in c.incidents]
    wins = sorted((max(c.start, s), min(c.end, e)) for s, e in wins if e > s)
    merged: list[list[int]] = []
    for s, e in wins:
        if e <= s:
            continue
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    rows: list[dict] = []
    for s, e in merged:
        it, _ = collect.rollup_rows(c.db, (s // MINUTE) * MINUTE, e)
        for r in it:
            if len(rows) >= MAX_EXCERPT_ROWS:
                c.sc.limits.append(("l.capped", {"n": MAX_EXCERPT_ROWS}))
                return rows
            k = r.get("kind")
            if k not in ("internet", "gateway", "tcp", "dns", "system_dns", "https", "device", "link"):
                continue
            n = collect._num(r.get("latency_count"))
            rows.append(dict(minute_ms=r.get("minute_ms"), path=r.get("path"), kind=k, checks=r.get("n"),
                             ok=r.get("ok"), failed=r.get("failed"), unknown=r.get("missing"),
                             latency_avg_ms=collect._num(r.get("latency_sum")) / n if n else None,
                             up_ms=r.get("up_ms"), down_ms=r.get("down_ms")))
    return rows


# ---------------------------------------------------------------------------------------
# writers
# ---------------------------------------------------------------------------------------

FORMULA = ("=", "+", "-", "@", "\t", "\r", "\n", "|", "%")


def cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v) if isinstance(v, float) else str(v)
    s = str(v)
    if s.startswith(FORMULA):
        s = "'" + s        # neutralize spreadsheet formulas (defense in depth; enums never start so)
    return s


def to_csv(name: str, rows: list[list]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    w.writerow([col for col, _ in SCHEMAS[name]])
    for r in rows:
        w.writerow([cell(v) for v in r])
    return ("﻿" + buf.getvalue()).encode("utf-8")


def to_json_obj(tables: dict[str, list[list]], names) -> dict:
    return {n: {"columns": [c for c, _ in SCHEMAS[n]], "rows": tables[n]} for n in names}


def dumps(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")


README = """VERA NOC sanitized export ({fmt})

Fixed-schema numeric and enumerated data only. No names, remarks, addresses, network names,
device or adapter identifiers, login data or free text are included. Times are UTC Unix
milliseconds (*_ms); display them in Europe/Sarajevo. Empty cell = not measured.
Whole-period tables come from one-minute summaries. excerpt_minutes.csv is a bounded
high-resolution excerpt around interruptions and incidents only (at most {cap} rows).
Target names other than well-known public resolvers are pseudonyms (for example tcp-2).

VERA NOC anonimizirani izvoz: samo brojevi i vrijednosti iz fiksnih lista, bez imena, biljeski,
adresa, naziva mreza, identifikatora uredjaja, lozinki ili slobodnog teksta. Vremena su UTC
milisekunde; prazna celija znaci da nije izmjereno.
"""


def manifest(report: str, language: str, start_ms: int, end_ms: int, generated_ms: int,
             files: list[tuple[str, int, bytes]]) -> dict:
    return {"format": FORMAT, "report": report if report in E_REPORT else "other",
            "language": language if language in ("en", "bs") else "en",
            "start_ms": int(start_ms), "end_ms": int(end_ms), "generated_ms": int(generated_ms),
            "timezone": "Europe/Sarajevo", "aggregation": "minute-rollups",
            "excerpt": {"file": "excerpt_minutes.csv", "resolution": "minute", "max_rows": MAX_EXCERPT_ROWS},
            "files": [{"name": n, "rows": rows, "sha256": hashlib.sha256(b).hexdigest()} for n, rows, b in files]}


# ---------------------------------------------------------------------------------------
# guard
# ---------------------------------------------------------------------------------------

_RX = [
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")),
    ("mac", re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}(?:\1[0-9A-Fa-f]{2}){4}(?![0-9A-Fa-f])")),
    ("mac-dot", re.compile(r"(?i)\b[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4}\b")),
    ("guid", re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}")),
    ("hex-id", re.compile(r"(?<![0-9A-Za-z])(?=[0-9A-Fa-f]*[A-Fa-f])[0-9A-Fa-f]{12,}(?![0-9A-Za-z])")),
    ("long-number", re.compile(r"(?<![0-9A-Za-z.])\d{17,}")),
    ("url", re.compile(r"(?i)\b(?:https?|ftp|file|wss?)://|\bwww\.")),
    ("secret", re.compile(r"(?i)pass(?:word|wd|phrase)?|secret|token|bearer|api[_-]?key|authori[sz]ation|"
                          r"cookie|session|ssid|bssid|psk|credential|private[_-]?key|BEGIN [A-Z ]*KEY")),
    ("unc", re.compile(r"\\\\[A-Za-z0-9]|[A-Za-z]:\\")),
]
_V4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_V6 = re.compile(r"(?i)(?<![0-9a-z:])(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}(?![0-9a-z:])")
_FIXED_VOCAB: str | None = None


def fixed_vocab() -> str:
    global _FIXED_VOCAB
    if _FIXED_VOCAB is None:
        parts = [README, FORMAT, "Europe/Sarajevo minute-rollups excerpt_minutes.csv true false null",
                 "manifest tables columns rows files name sha256 format report language start_ms end_ms",
                 "generated_ms timezone aggregation excerpt file resolution minute max_rows dataset.json",
                 "README.txt csv json zip"]
        for name, schema in SCHEMAS.items():
            parts.append(name)
            for col, kind in schema:
                parts.append(col)
                if isinstance(kind, tuple):
                    parts.extend(kind[1])
        parts.extend(E_REPORT)
        _FIXED_VOCAB = "\n".join(parts).lower()
    return _FIXED_VOCAB


def taint(c: Ctx) -> list[str]:
    """Free-text strings present in the source data that must never appear in an export."""
    found: set[str] = set()

    def walk(v, depth=0):
        if depth > 8 or len(found) > 5000:
            return
        if isinstance(v, str):
            s = " ".join(v.split())
            if len(s) >= 5 and sum(ch.isalpha() for ch in s) >= 3 and s.lower() not in fixed_vocab():
                found.add(s)
                for tok in re.split(r"[\s,;]+", s):
                    tok = tok.strip(".:()[]{}'\"!?")
                    if len(tok) >= 4 and sum(ch.isalpha() for ch in tok) >= 3 and tok.lower() not in fixed_vocab():
                        found.add(tok)
        elif isinstance(v, dict):
            for k, x in v.items():
                walk(x, depth + 1)
        elif isinstance(v, (list, tuple)):
            for x in v[:500]:
                walk(x, depth + 1)

    walk(c.site)
    for rec in c.staff + c.changes + c.switch + c.router:
        walk(rec.get("data"))
        walk(rec.get("id"))
    for inc in c.incidents:
        walk(inc)
    for ev in c.events():
        walk(ev.get("provider"))
    return sorted(found, key=len, reverse=True)


def guard(name: str, data: bytes, taints: list[str]) -> None:
    text = data.decode("utf-8", errors="strict").lstrip("﻿")
    if name == "manifest.json":
        text = re.sub(r'"sha256":"[0-9a-f]{64}"', '"sha256":""', text)
    for label, rx in _RX:
        m = rx.search(text)
        if m:
            raise SanitizeError(f"{name}: blocked {label} pattern")
    for m in _V4.finditer(text):
        if m.group(0) not in PUBLIC_TARGETS:
            raise SanitizeError(f"{name}: blocked IPv4 literal")
    for m in _V6.finditer(text):
        tok = m.group(0)
        if tok.count(":") >= 2 and tok.lower() not in PUBLIC_TARGETS and re.search(r"[0-9a-f]", tok, re.I):
            raise SanitizeError(f"{name}: blocked IPv6 literal")
    low = text.lower()
    for t in taints:
        if t.lower() in low:
            raise SanitizeError(f"{name}: blocked free text from source data")
    if name.endswith(".csv"):
        for row in csv.reader(io.StringIO(text)):
            for v in row:
                if v.startswith(("=", "+", "@", "\t", "\r", "|", "%")) or (
                        v.startswith("-") and not re.fullmatch(r"-\d+(?:\.\d+)?(?:e[+-]?\d+)?", v)):
                    raise SanitizeError(f"{name}: blocked formula-like cell")


# ---------------------------------------------------------------------------------------
# entry points
# ---------------------------------------------------------------------------------------

def _atomic(path: Path, data: bytes) -> None:
    tmp = path.with_suffix(path.suffix + ".part")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def write(c: Ctx, report: str, fmt: str, path: Path, generated_ms: int) -> None:
    tables = dataset(c, report, generated_ms)
    taints = taint(c)
    if fmt == "csv":
        name = PRIMARY[report]
        data = to_csv(name, tables[name])
        guard(f"{name}.csv", data, taints)
        _atomic(path, data)
        return
    names = list(SCHEMAS)
    if fmt == "json":
        body = to_json_obj(tables, names)
        obj = {"manifest": manifest(report, c.t.lang, c.start, c.end, generated_ms, []), "tables": body}
        data = dumps(obj)
        guard("dataset.json", data, taints)
        _atomic(path, data)
        return
    files: list[tuple[str, int, bytes]] = []
    for n in names:
        files.append((f"{n}.csv", len(tables[n]), to_csv(n, tables[n])))
    files.append(("dataset.json", sum(len(v) for v in tables.values()), dumps(to_json_obj(tables, names))))
    files.append(("README.txt", 0, README.format(fmt=FORMAT, cap=MAX_EXCERPT_ROWS).encode("ascii")))
    man = dumps(manifest(report, c.t.lang, c.start, c.end, generated_ms, files))
    for n, _, b in files:
        guard(n, b, taints)
    guard("manifest.json", man, taints)
    buf = io.BytesIO()
    import time as _t
    stamp = _t.gmtime(generated_ms / 1000)[:6]
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for n, _, b in files + [("manifest.json", 0, man)]:
            info = zipfile.ZipInfo(n, date_time=max(stamp, (1980, 1, 1, 0, 0, 0)))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, b)
    _atomic(path, buf.getvalue())
