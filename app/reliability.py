"""Interval-weighted reliability statistics from minute rollups (no UI, no network).

`analyze(db, start_ms, end_ms, settings)` streams `db.rollups()` once (never the
raw archive of a long period), plus two small labelled raw reads:

* a recent raw subset (the last <= 6 h of the range, <= 250k samples) for exact
  latency percentiles, jitter and Wi-Fi roams;
* up to 24 evenly spaced single raw minutes, used only to confirm that the two
  paths had verified, distinct sources before any dual-path correlation is shown.

Everything returned is JSON-safe. Percentages are 0..100, durations ms, times
UTC ms; local grouping (weekday, hour, day, trading periods) is Europe/Sarajevo.
Definitions are in documentation/STATISTICS.md. Nothing here predicts.
"""
from __future__ import annotations

import datetime as dt
import math
import time
from array import array
from bisect import bisect_left
from statistics import median

from .model import PATHS
from .timeutil import DAY, MINUTE, ZONE, local

HOUR = 3_600_000
INTERNET_KINDS = frozenset(("internet", "tcp", "dns", "https", "service", "system_dns"))
LATENCY_KINDS = frozenset(("gateway", "tcp", "dns", "https", "device", "internet", "service",
                           "system_dns"))
LOCAL_KINDS = frozenset(("gateway", "device", "link", "wifi", "counters"))
STAT_KINDS = INTERNET_KINDS | LOCAL_KINDS
KIND_LABEL = {"internet": "Internet (TCP quorum)", "service": "Internet service (either path)",
              "tcp": "TCP", "dns": "DNS", "https": "HTTPS", "gateway": "Gateway (ICMP)",
              "device": "Device", "link": "Link", "wifi": "Wi-Fi association",
              "counters": "Interface counters", "system_dns": "System DNS"}
MICRO_MS = 60_000                      # an interruption shorter than this is "micro"
DURATION_BINS = ((10_000, "< 10 s"), (60_000, "10–60 s"), (5 * MINUTE, "1–5 min"),
                 (15 * MINUTE, "5–15 min"), (HOUR, "15–60 min"), (None, "> 1 h"))
RAW_SPAN_MS = 6 * HOUR
RAW_LIMIT = 250_000
RAW_PER_SERIES = 60_000
EVIDENCE_MINUTES = 24
MIN_COVERAGE = 80.0                    # below this a figure is flagged "insufficient coverage"
LOW_QUALITY = 40                       # Wi-Fi signal quality (%) counted as a wireless issue
BASELINE_WINDOWS = ((5 * MINUTE, "5 min"), (30 * MINUTE, "30 min"), (6 * HOUR, "6 h"),
                    (DAY, "24 h"), (7 * DAY, "7 days"))
EWMA_HALF_LIFE_MIN = 15.0
HEAT_METRICS = ("Internet service", "Ethernet internet", "Wi-Fi internet", "DNS failures",
                "Gateway loss", "Wi-Fi issues", "Ethernet issues")


# ----------------------------------------------------------------- small helpers
def pct(part, whole):
    return round(min(100.0, max(0.0, part * 100.0 / whole)), 4) if whole else None


def quantile(sorted_values, q):
    """Linear-interpolated quantile of an already sorted sequence (None if empty)."""
    n = len(sorted_values)
    if not n:
        return None
    if n == 1:
        return float(sorted_values[0])
    pos = (n - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, n - 1)
    return float(sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo))


def robust(values):
    """(median, MAD) of a sequence, or (None, None)."""
    if not values:
        return None, None
    m = median(values)
    return m, median(abs(v - m) for v in values)


def periods(trading_start=12, trading_end=21):
    """Named local busy periods [(name, start_hour, end_hour)], non-overlapping, ordered."""
    ts, te = int(trading_start), int(trading_end)
    if not 0 <= ts < te <= 24:
        ts, te = 12, 21
    plan = [("Overnight", 0, min(6, ts)), ("Before opening", 6, ts),
            ("Lunch", ts, min(15, te)), ("Afternoon", max(ts, 15), min(18, te)),
            ("Evening", max(ts, 18), te), ("After closing", te, 24)]
    return [(n, a, b) for n, a, b in plan if b > a]


class _Hours:
    """Local calendar facts per UTC hour (Sarajevo offsets are whole hours)."""

    def __init__(self):
        self.cache = {}

    def __call__(self, ms):
        h = ms // HOUR
        hit = self.cache.get(h)
        if hit is None:
            d = local(h * HOUR)
            hit = self.cache[h] = (d.weekday(), d.hour, d.date().isoformat())
        return hit


def calendar(start, end, hours: _Hours):
    """Length in ms of [start,end) per (weekday,hour), per local day and per hour-of-day."""
    cells, days, hod = {}, {}, {}
    t = start
    while t < end:
        nxt = min(end, (t // HOUR + 1) * HOUR)
        wd, hr, day = hours(t)
        span = nxt - t
        cells[(wd, hr)] = cells.get((wd, hr), 0) + span
        days[day] = days.get(day, 0) + span
        hod[hr] = hod.get(hr, 0) + span
        t = nxt
    return cells, days, hod


# ----------------------------------------------------------------- per-series accumulator
class Series:
    __slots__ = ("path", "kind", "target", "n", "ok", "failed", "missing", "verified",
                 "observed", "up", "down", "lat_sum", "lat_count", "lat_min", "lat_max",
                 "loss_n", "timeouts", "outside", "rows", "errors", "means", "ups",
                 "run_start", "run_last", "run_ms", "runs", "flaps", "prev_down", "prev_minute",
                 "bssid")

    def __init__(self, key):
        self.path, self.kind, self.target = key
        self.n = self.ok = self.failed = self.missing = self.verified = 0
        self.observed = self.up = self.down = 0
        self.lat_sum = 0.0
        self.lat_count = 0
        self.lat_min = self.lat_max = None
        self.loss_n = self.timeouts = self.outside = self.rows = self.errors = 0
        self.means = array("d")
        self.ups = array("d")
        self.run_start = self.run_last = None
        self.run_ms = 0
        self.runs = []          # (start_ms, down_ms)
        self.flaps = 0          # up -> down transitions between adjacent minutes
        self.prev_down = None
        self.prev_minute = None
        self.bssid = {}

    def add(self, r, minute):
        self.rows += 1
        self.n += r["n"]
        self.ok += r["ok"]
        self.failed += r["failed"]
        self.missing += r["missing"]
        self.verified += r["verified"]
        self.observed += r["observed_ms"]
        self.up += r["up_ms"]
        down = r["down_ms"]
        self.down += down
        self.loss_n += r["loss_n"]
        self.timeouts += r["timeouts"]
        self.errors += r.get("errors") or 0
        lc = r["latency_count"]
        if lc:
            self.lat_sum += r["latency_sum"]
            self.lat_count += lc
            lo, hi = r["latency_min"], r["latency_max"]
            if lo is not None and (self.lat_min is None or lo < self.lat_min):
                self.lat_min = lo
            if hi is not None and (self.lat_max is None or hi > self.lat_max):
                self.lat_max = hi
            self.means.append(r["latency_sum"] / lc)
            self.ups.append(r["up_ms"])
        # interruptions: adjacent minutes with down time form one interruption
        is_down = down > 0
        if is_down:
            if self.run_last is not None and minute - self.run_last == MINUTE:
                self.run_ms += down
            else:
                self._close()
                self.run_start, self.run_ms = minute, down
            self.run_last = minute
        if self.prev_down is False and is_down and self.prev_minute == minute - MINUTE:
            self.flaps += 1
        if r["observed_ms"] or is_down:
            self.prev_down, self.prev_minute = is_down, minute
        b = r.get("bssid")
        if b:
            self.bssid[b] = self.bssid.get(b, 0) + 1

    def _close(self):
        if self.run_start is not None:
            self.runs.append((self.run_start, self.run_ms))
        self.run_start, self.run_ms, self.run_last = None, 0, None

    def finish(self, length):
        self._close()
        out = {"path": self.path, "kind": self.kind, "target": self.target,
               "label": KIND_LABEL.get(self.kind, self.kind),
               "local": self.kind in LOCAL_KINDS, "n": self.n, "ok": self.ok,
               "failed": self.failed, "missing": self.missing, "verified": self.verified,
               "observed_ms": self.observed, "up_ms": self.up, "down_ms": self.down,
               "unknown_ms": max(0, length - self.observed),
               "availability": pct(self.up, self.observed), "coverage": pct(self.observed, length),
               "outside_ms": self.outside, "errors": self.errors,
               "timeouts": self.timeouts, "loss_n": self.loss_n}
        durations = [d for _, d in self.runs]
        out.update(interruptions=len(durations),
                   micro=sum(1 for d in durations if d < MICRO_MS),
                   longest_ms=max(durations) if durations else 0,
                   longest_start_ms=max(self.runs, key=lambda x: x[1])[0] if durations else None,
                   mtbi_ms=(self.up / len(durations)) if durations else None,
                   mttr_ms=(sum(durations) / len(durations)) if durations else None,
                   histogram=histogram(durations), state_changes=self.flaps)
        out["loss"] = pct(self.timeouts, self.loss_n) if self.kind in ("gateway", "device") else None
        out["mean_ms"] = round(self.lat_sum / self.lat_count, 3) if self.lat_count else None
        out["min_ms"], out["max_ms"] = self.lat_min, self.lat_max
        ordered = sorted(self.means)
        for name, q in (("p50", .5), ("p90", .9), ("p95", .95), ("p99", .99)):
            v = quantile(ordered, q)
            out[name] = round(v, 3) if v is not None else None
        degraded = 0.0
        threshold = None
        if len(ordered) >= 30:
            m, mad = robust(ordered)
            threshold = m + max(3 * 1.4826 * mad, 0.25 * m, 1.0)
            degraded = sum(u for v, u in zip(self.means, self.ups) if v > threshold)
        out["degraded_ms"] = int(degraded)
        out["degraded_threshold_ms"] = round(threshold, 3) if threshold is not None else None
        out["minutes_with_latency"] = len(ordered)
        if self.bssid:
            out["bssid_minutes"] = dict(sorted(self.bssid.items(), key=lambda kv: -kv[1])[:20])
        return out


def histogram(durations):
    counts = [0] * len(DURATION_BINS)
    for d in durations:
        for i, (limit, _) in enumerate(DURATION_BINS):
            if limit is None or d < limit:
                counts[i] += 1
                break
    return [{"label": name, "count": c} for (_, name), c in zip(DURATION_BINS, counts)]


# ----------------------------------------------------------------- minute-level combinations
class _Minute:
    """Facts for the minute being streamed; flushed when the minute changes."""

    __slots__ = ("ms", "inet", "gw", "dns", "wifi_fail", "wifi_low", "link_fail", "errors",
                 "dns_ok", "dns_failed", "service")

    def __init__(self, ms):
        self.ms = ms
        self.inet = {}          # path -> (observed, up, down, lat_sum, lat_count)
        self.gw = {}            # path -> (timeouts, loss_n, lat_sum, lat_count)
        self.dns = {}           # path -> [lat_sum, lat_count]
        self.dns_ok = {}
        self.dns_failed = {}
        self.wifi_fail = False
        self.wifi_low = False
        self.link_fail = {}
        self.errors = {}
        self.service = None


class _Cell:
    __slots__ = ("observed", "down", "bad", "total")

    def __init__(self):
        self.observed = self.down = self.bad = self.total = 0


class Analysis:
    def __init__(self, start, end, settings=None):
        cfg = settings or {}
        self.start, self.end = int(start), int(end)
        self.length = max(0, self.end - self.start)
        self.ts = int(cfg.get("trading_start", 12))
        self.te = int(cfg.get("trading_end", 21))
        self.plan = periods(self.ts, self.te)
        self.hours = _Hours()
        self.series = {}
        self.minute = None
        self.rows = 0
        self.skipped_outside = 0
        self.heat = {m: {} for m in HEAT_METRICS}
        self.daily = {}
        self.period = {}
        self.trading = {}
        self.base = {}          # name -> (times array, values array)
        self.corr = dict(minutes_both=0, eth_down_min=0, wifi_down_min=0, both_down_min=0,
                         eth_down_ms=0, wifi_down_ms=0, both_down_ms=0)
        self.cond = {p: dict(gw_loss_min=0, gw_loss_and_down=0, observed_min=0, down_min=0)
                     for p in PATHS}
        self.roam_minutes = 0
        self.prev_bssid = None

    # -- streaming --------------------------------------------------------
    def feed(self, rows):
        series = self.series
        for r in rows:
            kind = r["kind"]
            if kind not in STAT_KINDS:
                continue
            if r["minute_ms"] < self.start or r["minute_ms"] >= self.end:
                continue
            minute = r["minute_ms"] // MINUTE * MINUTE     # edge minutes start mid-minute
            if self.minute is None or minute != self.minute.ms:
                if self.minute is not None:
                    self._flush(self.minute)
                self.minute = _Minute(minute)
            self.rows += 1
            key = (r["path"], kind, r["target"])
            s = series.get(key)
            if s is None:
                s = series[key] = Series(key)
            if r.get("outside"):
                s.outside += r["observed_ms"] or MINUTE
                if kind in INTERNET_KINDS:
                    self.skipped_outside += 1
                    continue            # Internet figures never use a wrong network
            s.add(r, minute)
            self._minute_facts(r, kind)
        if self.minute is not None:
            self._flush(self.minute)
            self.minute = None

    def _minute_facts(self, r, kind):
        m = self.minute
        p = r["path"]
        if kind == "internet":
            m.inet[p] = (r["observed_ms"], r["up_ms"], r["down_ms"], r["latency_sum"],
                         r["latency_count"])
        elif kind == "service":
            m.service = (r["observed_ms"], r["up_ms"], r["down_ms"])
        elif kind == "gateway":
            old = m.gw.get(p, (0, 0, 0.0, 0))
            m.gw[p] = (old[0] + r["timeouts"], old[1] + r["loss_n"],
                       old[2] + r["latency_sum"], old[3] + r["latency_count"])
        elif kind == "dns":
            acc = m.dns.setdefault(p, [0.0, 0])
            acc[0] += r["latency_sum"]
            acc[1] += r["latency_count"]
            m.dns_ok[p] = m.dns_ok.get(p, 0) + r["ok"]
            m.dns_failed[p] = m.dns_failed.get(p, 0) + r["failed"]
        elif kind == "wifi":
            if r["failed"]:
                m.wifi_fail = True
            low = r.get("low")
            if isinstance(low, (list, tuple)) and low and isinstance(low[0], (int, float)) \
                    and low[0] < LOW_QUALITY:
                m.wifi_low = True
            b = r.get("bssid")
            if b:
                if self.prev_bssid is not None and b != self.prev_bssid:
                    self.roam_minutes += 1
                self.prev_bssid = b
        elif kind == "link":
            if r["failed"] or r["down_ms"]:
                m.link_fail[p] = True
        elif kind == "counters":
            if r.get("errors"):
                m.errors[p] = m.errors.get(p, 0) + r["errors"]

    def _cell(self, metric, wd, hr):
        cells = self.heat[metric]
        c = cells.get((wd, hr))
        if c is None:
            c = cells[(wd, hr)] = _Cell()
        return c

    def _flush(self, m):
        wd, hr, day = self.hours(m.ms)
        ms = m.ms
        inside = self.ts <= hr < self.te
        period = next((n for n, a, b in self.plan if a <= hr < b), "Other")
        # availability-type heat + daily/period/trading tables (internet per path + service)
        for p, (obs, up, down, ls, lc) in m.inet.items():
            c = self._cell(p + " internet", wd, hr) if p in PATHS else None
            if c is not None:
                c.observed += obs
                c.down += down
            for table, k in ((self.daily, (day, p)), (self.period, (period, p)),
                             (self.trading, ("inside" if inside else "outside", p))):
                acc = table.get(k)
                if acc is None:
                    acc = table[k] = [0, 0, 0, 0]       # observed, up, down, down-minutes
                acc[0] += obs
                acc[1] += up
                acc[2] += down
                acc[3] += 1 if down else 0
            if lc:
                self._base(p + " Internet latency", ms, ls / lc)
            if obs:
                self._base(p + " Internet availability", ms, up * 100.0 / obs)
        if m.service is not None:
            obs, up, down = m.service
            c = self._cell("Internet service", wd, hr)
            c.observed += obs
            c.down += down
            for table, k in ((self.daily, (day, "System")), (self.period, (period, "System")),
                             (self.trading, ("inside" if inside else "outside", "System"))):
                acc = table.get(k)
                if acc is None:
                    acc = table[k] = [0, 0, 0, 0]
                acc[0] += obs
                acc[1] += up
                acc[2] += down
                acc[3] += 1 if down else 0
        for p, (timeouts, loss_n, ls, lc) in m.gw.items():
            c = self._cell("Gateway loss", wd, hr)
            c.bad += timeouts
            c.total += loss_n
            if loss_n:
                self._base(p + " Gateway loss", ms, timeouts * 100.0 / loss_n)
            if lc:
                self._base(p + " Gateway latency", ms, ls / lc)
        for p, (ls, lc) in m.dns.items():
            c = self._cell("DNS failures", wd, hr)
            c.bad += m.dns_failed.get(p, 0)
            c.total += m.dns_ok.get(p, 0) + m.dns_failed.get(p, 0)
            if lc:
                self._base(p + " DNS latency", ms, ls / lc)
        # per-path "issue" minutes (local + internet evidence, minute resolution)
        for p, metric in (("Wi-Fi", "Wi-Fi issues"), ("Ethernet", "Ethernet issues")):
            seen = p in m.inet or p in m.gw or (p == "Wi-Fi" and (m.wifi_fail or m.wifi_low)) \
                or p in m.link_fail
            if not seen:
                continue
            issue = (m.inet.get(p, (0, 0, 0))[2] > 0 or m.gw.get(p, (0,))[0] > 0
                     or m.link_fail.get(p) or m.errors.get(p, 0) > 0
                     or (p == "Wi-Fi" and (m.wifi_fail or m.wifi_low)))
            c = self._cell(metric, wd, hr)
            c.total += 1
            c.bad += 1 if issue else 0
        # conditional failure (same path): internet down given gateway loss
        for p in PATHS:
            if p in m.inet and m.inet[p][0]:
                cc = self.cond[p]
                down = m.inet[p][2] > 0
                cc["observed_min"] += 1
                cc["down_min"] += down
                if p in m.gw and m.gw[p][0] > 0:
                    cc["gw_loss_min"] += 1
                    cc["gw_loss_and_down"] += down
        # dual path overlap (shown only when distinct sources are confirmed)
        e, w = m.inet.get("Ethernet"), m.inet.get("Wi-Fi")
        if e and w and e[0] and w[0]:
            c = self.corr
            c["minutes_both"] += 1
            ed, wd_ = e[2] > 0, w[2] > 0
            c["eth_down_min"] += ed
            c["wifi_down_min"] += wd_
            c["both_down_min"] += ed and wd_
            c["eth_down_ms"] += e[2]
            c["wifi_down_ms"] += w[2]
            c["both_down_ms"] += min(e[2], w[2])

    def _base(self, name, ms, value):
        pair = self.base.get(name)
        if pair is None:
            pair = self.base[name] = (array("q"), array("d"))
        pair[0].append(ms)
        pair[1].append(value)

    # -- results ----------------------------------------------------------
    def result(self):
        cells, days, hod = calendar(self.start, self.end, self.hours)
        stats = [s.finish(self.length) for s in self.series.values()]
        stats.sort(key=lambda s: (PATHS.index(s["path"]) if s["path"] in PATHS else 9,
                                  sorted(STAT_KINDS).index(s["kind"]), s["target"]))
        out = {"start_ms": self.start, "end_ms": self.end, "length_ms": self.length,
               "rollup_rows": self.rows, "outside_rows_excluded": self.skipped_outside,
               "trading": {"start": self.ts, "end": self.te}, "series": stats,
               "paths": self._paths(stats), "heat": self._heat(cells),
               "daily": self._daily(days), "periods": self._periods(cells),
               "trading_split": self._trading(cells), "baselines": self._baselines(),
               "conditional": self._conditional(), "roam_minutes": self.roam_minutes}
        return out

    def _paths(self, stats):
        out = {}
        for p in (*PATHS, "System"):
            mine = [s for s in stats if s["path"] == p]
            inet = next((s for s in mine if s["kind"] in ("internet", "service")), None)
            gw = [s for s in mine if s["kind"] == "gateway"]
            dns = [s for s in mine if s["kind"] == "dns"]
            web = [s for s in mine if s["kind"] == "https"]
            link = [s for s in mine if s["kind"] == "link"]
            counters = [s for s in mine if s["kind"] == "counters"]
            if not mine:
                continue
            row = {"path": p, "internet": inet}
            row["gateway_loss"] = pct(sum(s["timeouts"] for s in gw), sum(s["loss_n"] for s in gw))
            row["dns_success"] = pct(sum(s["ok"] for s in dns),
                                     sum(s["ok"] + s["failed"] for s in dns))
            row["https_success"] = pct(sum(s["ok"] for s in web),
                                       sum(s["ok"] + s["failed"] for s in web))
            row["link_changes"] = sum(s["state_changes"] for s in link)
            row["errors"] = sum(s["errors"] for s in counters)
            hours = max(1e-9, self.length / HOUR)
            row["errors_per_hour"] = round(row["errors"] / hours, 3) if counters else None
            row["link_changes_per_day"] = round(row["link_changes"] / (self.length / DAY), 3) \
                if link and self.length else None
            out[p] = row
        return out

    def _heat(self, cells):
        out = {}
        for metric, data in self.heat.items():
            grid = []
            for wd in range(7):
                row = []
                for hr in range(24):
                    span = cells.get((wd, hr), 0)
                    c = data.get((wd, hr))
                    if metric in ("Gateway loss", "DNS failures", "Wi-Fi issues", "Ethernet issues"):
                        value = pct(c.bad, c.total) if c else None
                        cov = (pct(c.total * MINUTE, span) if metric.endswith("issues") else
                               None) if c else 0.0
                        row.append({"value": value, "n": c.total if c else 0,
                                    "coverage": cov, "span_ms": span})
                    else:
                        value = pct(c.observed - c.down, c.observed) if c else None
                        row.append({"value": value, "observed_ms": c.observed if c else 0,
                                    "down_ms": c.down if c else 0, "span_ms": span,
                                    "coverage": pct(c.observed, span) if c else (0.0 if span else None)})
                grid.append(row)
            if any(cell["value"] is not None for row in grid for cell in row):
                out[metric] = grid
        return out

    def _daily(self, days):
        out = []
        for day in sorted(days):
            item = {"day": day, "span_ms": days[day]}
            for p in (*PATHS, "System"):
                acc = self.daily.get((day, p))
                if acc:
                    item[p] = {"availability": pct(acc[1], acc[0]),
                               "coverage": pct(acc[0], days[day]), "down_ms": acc[2],
                               "down_minutes": acc[3]}
            out.append(item)
        return out

    def _span_for(self, cells, hours):
        return sum(v for (wd, hr), v in cells.items() if hr in hours)

    def _periods(self, cells):
        out = []
        for name, a, b in self.plan:
            span = self._span_for(cells, range(a, b))
            item = {"name": name, "start_hour": a, "end_hour": b, "span_ms": span,
                    "trading": a >= self.ts and b <= self.te}
            for p in (*PATHS, "System"):
                acc = self.period.get((name, p))
                if acc:
                    item[p] = {"availability": pct(acc[1], acc[0]), "coverage": pct(acc[0], span),
                               "down_ms": acc[2], "down_minutes": acc[3]}
            out.append(item)
        return out

    def _trading(self, cells):
        out = {}
        spans = {"inside": self._span_for(cells, range(self.ts, self.te))}
        spans["outside"] = self.length - spans["inside"]
        for side in ("inside", "outside"):
            item = {"span_ms": spans[side]}
            for p in (*PATHS, "System"):
                acc = self.trading.get((side, p))
                if acc:
                    item[p] = {"availability": pct(acc[1], acc[0]),
                               "coverage": pct(acc[0], spans[side]), "down_ms": acc[2],
                               "down_minutes": acc[3]}
            out[side] = item
        return out

    def _conditional(self):
        out = {}
        for p, c in self.cond.items():
            if not c["observed_min"]:
                continue
            out[p] = {"observed_minutes": c["observed_min"],
                      "down_rate": pct(c["down_min"], c["observed_min"]),
                      "gateway_loss_minutes": c["gw_loss_min"],
                      "down_rate_given_gateway_loss": pct(c["gw_loss_and_down"], c["gw_loss_min"])}
        return out

    def _baselines(self):
        out = []
        end = self.end
        for name in sorted(self.base):
            times, values = self.base[name]
            if not len(times):
                continue
            ewma = _ewma(times, values, end)
            for window, label in BASELINE_WINDOWS:
                if window > self.length:
                    continue
                cur = _slice(times, values, end - window, end)
                days_back = 7 if window <= DAY else 1
                step = DAY if window <= DAY else 7 * DAY
                ref = []
                for k in range(1, days_back + 1):
                    a = end - window - k * step
                    if a < self.start:
                        break
                    ref.extend(_slice(times, values, a, a + window))
                out.append(_compare(name, label, window, cur, ref, ewma))
        return out


def _slice(times, values, a, b):
    lo = bisect_left(times, a)
    hi = bisect_left(times, b)
    return list(values[lo:hi])


def _ewma(times, values, end):
    """Exponentially weighted mean of minute values, half-life 15 min, up to end."""
    if not len(times):
        return None
    lam = math.log(2) / (EWMA_HALF_LIFE_MIN * MINUTE)
    lo = bisect_left(times, end - int(10 * EWMA_HALF_LIFE_MIN * MINUTE))
    num = den = 0.0
    for t, v in zip(times[lo:], values[lo:]):
        w = math.exp(-lam * (end - t))
        num += w * v
        den += w
    return round(num / den, 3) if den else None


def _compare(name, label, window, cur, ref, ewma):
    availability = name.endswith("availability")
    loss = name.endswith("loss")
    unit = "%" if availability or loss else "ms"
    need_cur = max(3, int(window / MINUTE * 0.5))
    need_ref = max(30, need_cur)
    item = {"series": name, "window": label, "window_ms": window, "unit": unit,
            "n_current": len(cur), "n_baseline": len(ref), "ewma": ewma,
            "current": None, "baseline": None, "mad": None, "z": None,
            "indicator": "Insufficient data"}
    if cur:
        item["current"] = round(median(cur) if not (availability or loss) else
                                sum(cur) / len(cur), 4)
    if ref:
        m, mad = robust(ref)
        item["baseline"] = round(m if not (availability or loss) else sum(ref) / len(ref), 4)
        item["mad"] = round(mad, 4)
    if len(cur) < need_cur or len(ref) < need_ref:
        return item
    m, mad = robust(ref)
    if availability or loss:
        scale = max(1.4826 * mad, 1.0)            # at least one percentage point
        center = item["baseline"]
    else:
        scale = max(1.4826 * mad, 0.05 * abs(m), 0.5)
        center = m
    z = (item["current"] - center) / scale
    item["z"] = round(z, 2)
    if abs(z) < 3:
        item["indicator"] = "Within usual range"
    else:
        worse = (z < 0) if availability else (z > 0)
        item["indicator"] = "Worse than usual" if worse else "Better than usual"
    return item


# ----------------------------------------------------------------- raw subsets
def raw_subset(rows, start, end):
    """Exact percentiles, jitter and roams from a bounded raw sample window."""
    lat = {}
    prev_bssid = {}
    roams = 0
    ap = {}
    count = 0
    first = last = None
    truncated = False
    for r in rows:
        count += 1
        if count > RAW_LIMIT:
            truncated = True
            break
        t = r["requested_ms"]
        first = t if first is None else first
        last = t
        kind = r["kind"]
        d = r.get("details") or {}
        if kind in INTERNET_KINDS and d.get("site_state") == "WRONG_NETWORK":
            continue
        if kind in LATENCY_KINDS and r["outcome"] in ("SUCCESS", "LATE_RESPONSE") \
                and isinstance(r["latency_ms"], (int, float)):
            if kind in ("tcp", "dns", "https", "internet") and r["verification"] != "VERIFIED":
                continue
            vals = lat.setdefault((r["path"], kind, r["target"]), [])
            if len(vals) < RAW_PER_SERIES:
                vals.append(float(r["latency_ms"]))
        if kind == "wifi":
            b = d.get("bssid")
            if b:
                a = ap.setdefault(b, {"bssid": b, "samples": 0, "q": []})
                a["samples"] += 1
                q = d.get("quality")
                if isinstance(q, (int, float)) and len(a["q"]) < 20000:
                    a["q"].append(q)
                pb = prev_bssid.get(r["path"])
                if pb is not None and pb != b:
                    roams += 1
                prev_bssid[r["path"]] = b
    series = []
    for (p, k, tgt), vals in lat.items():
        ordered = sorted(vals)
        jitter = (sum(abs(b - a) for a, b in zip(vals, vals[1:])) / (len(vals) - 1)
                  if len(vals) > 1 else None)
        series.append({"path": p, "kind": k, "target": tgt, "n": len(vals),
                       "p50": _r(quantile(ordered, .5)), "p90": _r(quantile(ordered, .9)),
                       "p95": _r(quantile(ordered, .95)), "p99": _r(quantile(ordered, .99)),
                       "jitter_ms": _r(jitter)})
    aps = []
    for a in ap.values():
        q = sorted(a.pop("q"))
        a.update(quality_min=q[0] if q else None, quality_median=quantile(q, .5),
                 quality_max=q[-1] if q else None)
        aps.append(a)
    span = (end - start) / HOUR
    return {"start_ms": start, "end_ms": end, "samples": min(count, RAW_LIMIT),
            "truncated": truncated, "first_ms": first, "last_ms": last, "series": series,
            "roams": roams, "roams_per_hour": round(roams / span, 3) if span > 0 else None,
            "aps": sorted(aps, key=lambda a: -a["samples"])}


def _r(v):
    return round(v, 3) if v is not None else None


def distinct_sources(minutes):
    """minutes: iterable of lists of internet samples (one list per sampled minute).

    Returns evidence that Ethernet and Wi-Fi used verified, distinct interfaces
    and sources in every sampled minute where both were observed.
    """
    checked = distinct = 0
    problems = []
    for rows in minutes:
        by = {}
        for r in rows:
            if r["path"] in PATHS and r["kind"] == "internet":
                by.setdefault(r["path"], []).append(r)
        if len(by) < 2:
            continue
        checked += 1
        e, w = by["Ethernet"], by["Wi-Fi"]
        ok = (all(x["verification"] == "VERIFIED" for x in e + w))
        se = {((x.get("details") or {}).get("source"), (x.get("details") or {}).get("index"))
              for x in e}
        sw = {((x.get("details") or {}).get("source"), (x.get("details") or {}).get("index"))
              for x in w}
        known = all(s and i is not None for s, i in se | sw)
        apart = known and not ({s for s, _ in se} & {s for s, _ in sw}) and \
            not ({i for _, i in se} & {i for _, i in sw})
        if ok and apart:
            distinct += 1
        elif len(problems) < 3:
            problems.append("unverified" if not ok else "source or interface shared"
                            if known else "source not recorded")
    return {"checked_minutes": checked, "distinct_minutes": distinct,
            "confirmed": checked >= 3 and distinct == checked, "problems": problems}


def correlation(corr, evidence):
    out = {"evidence": evidence, **corr}
    if not evidence["confirmed"]:
        out["status"] = "not shown"
        out["reason"] = ("Distinct verified sources could not be confirmed for both paths "
                         f"({evidence['distinct_minutes']} of {evidence['checked_minutes']} "
                         "sampled minutes).")
        return out
    if corr["minutes_both"] < 60:
        out["status"] = "not shown"
        out["reason"] = "Fewer than 60 minutes were observed on both paths."
        return out
    n = corr["minutes_both"]
    pe, pw = corr["eth_down_min"] / n, corr["wifi_down_min"] / n
    out["status"] = "shown"
    out["p_eth_down"] = round(pe * 100, 4)
    out["p_wifi_down"] = round(pw * 100, 4)
    out["p_wifi_given_eth"] = pct(corr["both_down_min"], corr["eth_down_min"])
    out["p_eth_given_wifi"] = pct(corr["both_down_min"], corr["wifi_down_min"])
    expected = pe * pw * n
    out["expected_both_if_independent"] = round(expected, 3)
    out["lift"] = round(corr["both_down_min"] / expected, 3) if expected > 0 else None
    return out


# ----------------------------------------------------------------- entry point
def analyze(db, start_ms, end_ms, settings=None, *, raw=True, evidence=True):
    """Full analysis of [start_ms, end_ms). Safe for a background worker."""
    t0 = time.monotonic()
    start, end = int(start_ms), int(end_ms)
    if end <= start:
        raise ValueError("Empty range")
    a = Analysis(start, end, settings)
    a.feed(db.rollups(start, end))
    out = a.result()
    raw_out = None
    if raw:
        rs = max(start, end - RAW_SPAN_MS)
        raw_out = raw_subset(db.iter_samples(rs, end), rs, end)
    out["raw"] = raw_out
    ev = {"checked_minutes": 0, "distinct_minutes": 0, "confirmed": False, "problems": []}
    if evidence:
        ev = distinct_sources(_evidence_minutes(db, a))
    out["correlation"] = correlation(a.corr, ev)
    out["notes"] = notes(out)
    out["compute_ms"] = round((time.monotonic() - t0) * 1000, 1)
    return out


def analyze_rows(rollups, start_ms, end_ms, settings=None, *, raw_rows=None,
                 evidence_minutes=()):
    """Same as analyze() for in-memory inputs (tests, tools)."""
    a = Analysis(start_ms, end_ms, settings)
    a.feed(rollups)
    out = a.result()
    rs = max(int(start_ms), int(end_ms) - RAW_SPAN_MS)
    out["raw"] = raw_subset(raw_rows, rs, int(end_ms)) if raw_rows is not None else None
    out["correlation"] = correlation(a.corr, distinct_sources(evidence_minutes))
    out["notes"] = notes(out)
    return out


def _evidence_minutes(db, a):
    # Only minutes where both paths reported internet rollups are useful.
    both = [t for t in _both_minutes(a)]
    if not both:
        return []
    picks = sorted({both[int(i * (len(both) - 1) / max(1, EVIDENCE_MINUTES - 1))]
                    for i in range(min(EVIDENCE_MINUTES, len(both)))})
    return [list(db.iter_samples(t, t + MINUTE, kind="internet")) for t in picks]


def _both_minutes(a):
    e = a.base.get("Ethernet Internet availability")
    w = a.base.get("Wi-Fi Internet availability")
    if not e or not w:
        return []
    return sorted(set(e[0]) & set(w[0]))


def notes(out):
    """Machine-readable caveats; the UI words them in the user's language."""
    items = []
    for s in out["series"]:
        if s["kind"] in ("internet", "service") and s["coverage"] is not None \
                and s["coverage"] < MIN_COVERAGE:
            items.append({"code": "low_coverage", "path": s["path"], "coverage": s["coverage"]})
    if not any(s["kind"] in ("internet", "service") for s in out["series"]):
        items.append({"code": "no_internet"})
    if out.get("outside_rows_excluded"):
        items.append({"code": "outside", "count": out["outside_rows_excluded"]})
    raw = out.get("raw")
    if raw and raw.get("truncated"):
        items.append({"code": "raw_truncated", "samples": raw.get("samples")})
    return items


def fmt_hours(a, b):
    return f"{a:02d}:00–{b:02d}:00" if b < 24 else f"{a:02d}:00–24:00"


def local_day_label(day_iso):
    d = dt.date.fromisoformat(day_iso)
    return d.strftime("%a %d %b")


__all__ = ["analyze", "analyze_rows", "periods", "quantile", "robust", "histogram",
           "raw_subset", "distinct_sources", "correlation", "HEAT_METRICS", "ZONE"]
