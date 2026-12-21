"""Streaming collection of report facts from the storage contract.

Only the public Database API from the board is used: rollups(), iter_samples(), records().

Cost model (measured on the 30-day QA database): db.rollups() for a month is a few seconds;
db.iter_samples() decodes EVERY sample of every minute it covers, whatever kind/path filter
is given (about 0.16 s per hour of recording). So:

* whole-period figures come from ONE pass over minute rollups;
* individual samples are read only in bounded, merged windows, each read once without
  filters and reduced to small tuples: interruption edges and evidence, staff ±5 min windows,
  and ONE detail pass (whole period up to DETAIL_FULL, otherwise only the last DETAIL_EXCERPT
  of the period) for Wi-Fi radio, adapter counters, percentiles and Windows events;
* every truncation is recorded in `limits` and printed in the report.

Measurements flagged as taken outside the expected site network (rollup 'outside' is True,
or a sample whose details.site_state is WRONG_NETWORK) are excluded from restaurant figures
and ISP evidence. A missing 'outside' field is NOT treated as site verification.

Nothing here invents a value: a figure without observations stays None.
"""
from __future__ import annotations

import bisect
import datetime as dt
import math
from array import array
from dataclasses import dataclass, field
from typing import Any, Iterable

from .text import ZONE

MINUTE = 60_000
HOUR = 3_600_000
DAY = 86_400_000
PATHS = ("Ethernet", "Wi-Fi")
UNKNOWN_OUTCOMES = frozenset(("SELF_ASSIGNED_ADDRESS", "INTERFACE_UNAVAILABLE", "PERMISSION_DENIED",
                              "PROBE_ERROR", "TARGET_UNVERIFIED", "MONITORING_GAP"))
GOOD_OUTCOMES = frozenset(("SUCCESS", "LATE_RESPONSE"))
VERIFIED_KINDS = frozenset(("tcp", "tcp6", "internet", "service", "dns", "https"))
OK, FAIL, UNK = 0, 1, 2

# Bounds (documented in REPORTS.md)
MAX_REFINE_SPAN = 2 * HOUR        # longest single interruption rescanned from individual checks
RAW_BUDGET = 12 * HOUR            # total recording time re-read for interruption edges/evidence
STAFF_BUDGET = 12 * HOUR          # total recording time re-read for staff ±5 min windows
MAX_STAFF_WINDOWS = 300
DETAIL_FULL = 6 * HOUR            # detail pass covers the whole period up to this length ...
DETAIL_EXCERPT = HOUR             # ... otherwise only the last hour of the period
MAX_PERCENTILE_VALUES = 400_000
MAX_EVENTS = 20_000
MAX_RECORDS = 2_000
PAD = 2 * MINUTE


def is_outside(s: dict) -> bool:
    d = s.get("details")
    return (s.get("verification") in ("WRONG_NETWORK","VPN_INTERFERENCE") or
            isinstance(d,dict) and d.get("site_state") in ("WRONG_NETWORK","VPN_INTERFERENCE"))


def classify(s: dict) -> int:
    """OK / FAIL / UNK for one sample, mirroring app.storage.summarize: unknown outcomes,
    failures of targets without a baseline and unverified Internet-side checks are unknown,
    never failures; LATE_RESPONSE counts as answered. Checks made outside the expected site
    network are unknown for restaurant purposes."""
    o = s.get("outcome")
    if o in UNKNOWN_OUTCOMES or (not s.get("baseline") and o != "SUCCESS"):
        return UNK
    if s.get("kind") in VERIFIED_KINDS and s.get("verification") != "VERIFIED":
        return UNK
    if is_outside(s) or (s.get("kind") in VERIFIED_KINDS | {"gateway","device"} and
                         (s.get("details") or {}).get("site") is False):
        return UNK
    return OK if o in GOOD_OUTCOMES else FAIL


def site_flag(s: dict) -> str:
    """'outside' | 'confirmed' (details.site is True) | 'unconfirmed' (False or not recorded)."""
    d = s.get("details") if isinstance(s.get("details"), dict) else {}
    if is_outside(s):
        return "outside"
    return "confirmed" if d.get("site") is True else "unconfirmed"


SUMS = ("n", "ok", "failed", "missing", "verified", "latency_sum", "latency_count", "observed_ms",
        "up_ms", "down_ms", "loss_n", "timeouts")


def _num(v) -> float:
    if v is None or isinstance(v, bool):
        return 0.0
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return f if math.isfinite(f) else 0.0


def _opt(v) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


class Acc:
    """Additive minute-rollup accumulator (unrolled for speed: ~1M rows per month)."""
    __slots__ = SUMS + ("lat_min", "lat_max", "rows")

    def __init__(self):
        self.n = self.ok = self.failed = self.missing = self.verified = 0
        self.latency_sum = 0.0
        self.latency_count = self.observed_ms = self.up_ms = self.down_ms = 0
        self.loss_n = self.timeouts = 0
        self.lat_min = None
        self.lat_max = None
        self.rows = 0

    def add(self, r: dict):
        g = r.get
        try:
            n, ok, failed, missing, verified = g("n") or 0, g("ok") or 0, g("failed") or 0, \
                g("missing") or 0, g("verified") or 0
            ls, lc, obs = g("latency_sum") or 0, g("latency_count") or 0, g("observed_ms") or 0
            up, down, loss, to = g("up_ms") or 0, g("down_ms") or 0, g("loss_n") or 0, g("timeouts") or 0
            total = n + ok + failed + missing + verified + ls + lc + obs + up + down + loss + to
            if total != total or total in (math.inf, -math.inf) or isinstance(total, str):
                raise TypeError
        except (TypeError, AttributeError):
            n, ok, failed, missing, verified, ls, lc, obs, up, down, loss, to = (_num(g(k)) for k in SUMS)
        self.rows += 1
        self.n += n
        self.ok += ok
        self.failed += failed
        self.missing += missing
        self.verified += verified
        self.latency_sum += ls
        self.latency_count += lc
        self.observed_ms += obs
        self.up_ms += up
        self.down_ms += down
        self.loss_n += loss
        self.timeouts += to
        lo = g("latency_min")
        if lo is not None:
            lo = _opt(lo)
            if lo is not None and (self.lat_min is None or lo < self.lat_min):
                self.lat_min = lo
        hi = g("latency_max")
        if hi is not None:
            hi = _opt(hi)
            if hi is not None and (self.lat_max is None or hi > self.lat_max):
                self.lat_max = hi

    def merge(self, o: "Acc"):
        self.rows += o.rows
        for k in SUMS:
            setattr(self, k, getattr(self, k) + getattr(o, k))
        if o.lat_min is not None and (self.lat_min is None or o.lat_min < self.lat_min):
            self.lat_min = o.lat_min
        if o.lat_max is not None and (self.lat_max is None or o.lat_max > self.lat_max):
            self.lat_max = o.lat_max

    # derived ---------------------------------------------------------------------------
    @property
    def latency(self) -> float | None:
        return self.latency_sum / self.latency_count if self.latency_count else None

    @property
    def decided(self) -> float:
        return self.ok + self.failed

    @property
    def success_pct(self) -> float | None:
        return 100.0 * self.ok / self.decided if self.decided else None

    @property
    def fail_pct(self) -> float | None:
        return 100.0 * self.failed / self.decided if self.decided else None

    @property
    def loss_pct(self) -> float | None:
        """Echo loss as app.storage records it for gateway/device checks: loss_n = echo attempts
        that answered or timed out, timeouts = the lost ones. Other kinds: failed share."""
        if self.loss_n:
            return min(100.0, 100.0 * self.timeouts / self.loss_n)
        return self.fail_pct

    @property
    def availability(self) -> float | None:
        known = self.up_ms + self.down_ms
        return 100.0 * self.up_ms / known if known else None


@dataclass
class Interruption:
    path: str
    start_ms: int                 # first failed check (precise) or first failing minute
    end_ms: int | None            # first successful check after, or end of last failing minute
    precise: bool
    last_ok_ms: int | None = None
    last_fail_ms: int | None = None
    failed_checks: int = 0
    evidence: dict | None = None

    @property
    def duration_ms(self) -> int | None:
        end = self.end_ms if self.end_ms is not None else self.last_fail_ms
        return None if end is None else max(0, end - self.start_ms)


@dataclass
class Scan:
    start_ms: int
    end_ms: int
    base_ms: int
    minutes: int
    totals: dict = field(default_factory=dict)      # (path, kind, target) -> Acc
    kinds: dict = field(default_factory=dict)       # (path, kind) -> Acc
    hourly: dict = field(default_factory=dict)      # (hour_ms, path, kind) -> Acc
    hourly_t: dict = field(default_factory=dict)    # (hour_ms, path, kind, target) -> Acc
    bits: dict = field(default_factory=dict)        # (path, kind) -> bytearray  1=ok 2=fail
    observed: dict = field(default_factory=dict)    # path -> bytearray (seconds observed /min)
    down: dict = field(default_factory=dict)        # path -> {minute_index: down_ms}
    tcp_fail: dict = field(default_factory=dict)    # path -> bytearray targets fully failing
    tcp_ok: dict = field(default_factory=dict)      # path -> bytearray targets answering
    outside: dict = field(default_factory=dict)     # path -> bytearray 1 = off-site minute
    site_rows: int = 0                              # rollup rows that carry the 'outside' field
    aux: dict = field(default_factory=dict)         # month-wide extras from rollups (see scan)
    rows: int = 0
    fallback: bool = False
    limits: list = field(default_factory=list)      # (key, kwargs)

    # ---------------------------------------------------------------------------------
    def acc(self, path: str, kind: str) -> Acc:
        return self.kinds.get((path, kind)) or Acc()

    def internet(self, path: str) -> Acc:
        return self.acc(path, "internet")

    def has_internet(self, path: str | None = None) -> bool:
        paths = (path,) if path else PATHS
        return any(self.acc(p, "internet").rows for p in paths)

    def coverage(self, path: str, start_ms: int | None = None, end_ms: int | None = None) -> float | None:
        span = (end_ms or self.end_ms) - (start_ms or self.start_ms)
        if span <= 0:
            return None
        if start_ms is None and end_ms is None:
            a = self.internet(path)
            return min(100.0, 100.0 * a.observed_ms / span) if a.rows else 0.0
        obs = self.observed.get(path)
        if obs is None:
            return 0.0
        i0, i1 = self.index(start_ms), self.index(end_ms - 1) + 1
        return min(100.0, 100.0 * sum(obs[max(0, i0):min(self.minutes, i1)]) * 1000 / span)

    def unknown_ms(self, path: str) -> int:
        span = self.end_ms - self.start_ms
        return max(0, int(span - min(span, self.internet(path).observed_ms)))

    def outside_ms(self, path: str) -> int:
        a = self.outside.get(path)
        return sum(a) * MINUTE if a is not None else 0

    def index(self, ms: int) -> int:
        return (ms - self.base_ms) // MINUTE

    def minute_ms(self, i: int) -> int:
        return self.base_ms + i * MINUTE

    def arr(self, path: str, kind: str) -> bytearray:
        key = (path, kind)
        a = self.bits.get(key)
        if a is None:
            a = self.bits[key] = bytearray(self.minutes)
        return a

    def service(self) -> Acc:
        """Site-level verdict written by the monitor: path System, kind service, target internet."""
        return self.kinds.get(("System", "service")) or Acc()

    def both_down_ms(self) -> int:
        """Both connections down at once: the monitor's site-level 'service' verdict when recorded,
        otherwise minutes in which both paths had a confirmed failure (minute resolution)."""
        svc = self.service()
        if svc.rows:
            return int(svc.down_ms)
        a, b = self.bits.get(("Ethernet", "internet")), self.bits.get(("Wi-Fi", "internet"))
        if a is None or b is None:
            return 0
        return sum(1 for x, y in zip(a, b) if x & 2 and y & 2) * MINUTE

    def trading_down_ms(self, open_h: int, close_h: int, path: str | None = None) -> int:
        total = 0
        cache: dict[int, int] = {}
        for p in ((path,) if path else PATHS):
            for i, ms in self.down.get(p, {}).items():
                hour = (self.minute_ms(i) // HOUR) * HOUR
                h = cache.get(hour)
                if h is None:
                    h = cache[hour] = dt.datetime.fromtimestamp(hour / 1000, ZONE).hour
                if open_h <= h < close_h:
                    total += ms
        return int(total)

    def runs(self, path: str, kind: str, test) -> list[tuple[int, int]]:
        a = self.bits.get((path, kind))
        if a is None:
            return [(0, self.minutes)] if test(0) else []
        out, s = [], None
        for i, v in enumerate(a):
            if test(v):
                if s is None:
                    s = i
            elif s is not None:
                out.append((s, i))
                s = None
        if s is not None:
            out.append((s, self.minutes))
        return out

    def gaps(self, path: str) -> list[tuple[int, int]]:
        """Periods with no Internet observation at the site for the path (ms bounds)."""
        out = []
        for i0, i1 in self.runs(path, "internet", lambda v: v == 0):
            s = max(self.start_ms, self.minute_ms(i0))
            e = min(self.end_ms, self.minute_ms(i1))
            if e > s:
                out.append((s, e))
        return out

    def state(self, path: str, kind: str, s_ms: int, e_ms: int) -> tuple[int, int, int]:
        """(minutes with any success, minutes with failure, minutes without data) in a window."""
        a = self.bits.get((path, kind))
        i0, i1 = max(0, self.index(s_ms)), min(self.minutes, self.index(e_ms - 1) + 1)
        if a is None:
            return 0, 0, max(0, i1 - i0)
        ok = fail = none = 0
        for v in a[i0:i1]:
            if v == 0:
                none += 1
            if v & 1:
                ok += 1
            if v & 2:
                fail += 1
        return ok, fail, none

    def outside_in(self, path: str, s_ms: int, e_ms: int) -> bool:
        a = self.outside.get(path)
        if a is None:
            return False
        i0, i1 = max(0, self.index(s_ms)), min(self.minutes, self.index(e_ms - 1) + 1)
        return any(a[i0:i1])


def rollup_rows(db, start_ms: int, end_ms: int) -> tuple[Iterable[dict], bool]:
    fn = getattr(db, "rollups", None)
    if callable(fn):
        return fn(start_ms, end_ms), False
    return _rollups_from_samples(db, start_ms, end_ms), True


def _rollups_from_samples(db, start_ms: int, end_ms: int) -> Iterable[dict]:
    """Rebuild minute summaries from individual samples (slow fallback, marked)."""
    cur: dict[tuple, dict] = {}
    minute = None
    for s in db.iter_samples(start_ms, end_ms):
        m = (int(s["started_ms"]) // MINUTE) * MINUTE
        if minute is not None and m > minute:
            yield from cur.values()
            cur = {}
        minute = m if minute is None else max(minute, m)
        key = (m, s["path"], s["kind"], s["target"])
        r = cur.get(key)
        if r is None:
            r = cur[key] = dict(minute_ms=m, path=s["path"], kind=s["kind"], target=s["target"],
                                latency_min=None, latency_max=None, outside=False,
                                **{k: 0 for k in SUMS})
        r["n"] += 1
        interval = int(s.get("interval_ms") or 1000)
        if s.get("verification") == "VERIFIED":
            r["verified"] += 1
        if is_outside(s):
            r["outside"] = True
        cls = classify(s)
        if cls == UNK:
            r["missing"] += 1
            continue
        r["observed_ms"] += interval
        if cls == OK:
            r["ok"] += 1
            r["up_ms"] += interval
            lat = _opt(s.get("latency_ms"))
            if lat is not None:
                r["latency_sum"] += lat
                r["latency_count"] += 1
                r["latency_min"] = lat if r["latency_min"] is None else min(r["latency_min"], lat)
                r["latency_max"] = lat if r["latency_max"] is None else max(r["latency_max"], lat)
        else:
            r["failed"] += 1
            r["down_ms"] += interval
        if s["kind"] in ("gateway", "device") and (cls == OK or s.get("outcome") == "TIMEOUT"):
            r["loss_n"] += 1                          # same meaning as app.storage.summarize
            r["timeouts"] += int(s.get("outcome") == "TIMEOUT")
    yield from cur.values()


_TRACKED = frozenset(("internet", "gateway", "dns", "system_dns", "https", "device", "link", "router",
                      "switch", "health", "service"))


def scan(db, start_ms: int, end_ms: int) -> Scan:
    """One pass over minute rollups. Per row: one accumulator add plus a few minute bits."""
    base = start_ms - start_ms % MINUTE
    minutes = max(1, -(-(end_ms - base) // MINUTE))
    sc = Scan(start_ms, end_ms, base, minutes)
    rows, sc.fallback = rollup_rows(db, start_ms, end_ms)
    hourly_t = sc.hourly_t
    aux = {"errors": {}, "q_min": None, "q_max": None, "bssid_changes": 0, "bssid_minutes": 0}
    last_bssid = None
    nrows = site_rows = 0
    for r in rows:
        try:
            m = int(r["minute_ms"])
            path, kind, target = str(r.get("path")), str(r.get("kind")), str(r.get("target"))
        except (KeyError, TypeError, ValueError):
            continue
        if m < base or m >= end_ms:
            continue
        i = (m - base) // MINUTE
        if "outside" in r:
            site_rows += 1
            if r["outside"] is True:
                o = sc.outside.get(path)
                if o is None:
                    o = sc.outside[path] = bytearray(minutes)
                o[i] = 1
                continue            # not a measurement of the restaurant network
        nrows += 1
        h = m - m % HOUR            # Europe/Sarajevo offsets are whole hours
        key = (h, path, kind, target)
        a = hourly_t.get(key)
        if a is None:
            a = hourly_t[key] = Acc()
        a.add(r)
        ok, failed = r.get("ok") or 0, r.get("failed") or 0
        if kind == "internet":
            up, down = _num(r.get("up_ms")), _num(r.get("down_ms"))
            flag = (1 if (up or (ok and not down)) else 0) | (2 if (down or (failed and not up)) else 0)
            sc.arr(path, kind)[i] |= flag
            obs = sc.observed.get(path)
            if obs is None:
                obs = sc.observed[path] = bytearray(minutes)
            obs[i] = min(60, obs[i] + int(round(_num(r.get("observed_ms")) / 1000)))
            if down:
                d = sc.down.setdefault(path, {})
                d[i] = d.get(i, 0) + down
        elif kind == "tcp":
            if ok:
                t = sc.tcp_ok.setdefault(path, bytearray(minutes))
                t[i] = min(255, t[i] + 1)
            elif failed:
                t = sc.tcp_fail.setdefault(path, bytearray(minutes))
                t[i] = min(255, t[i] + 1)
            sc.arr(path, kind)[i] |= (1 if ok else 0) | (2 if failed and not ok else 0)
        elif kind in _TRACKED:
            sc.arr(path, kind)[i] |= (1 if ok else 0) | (2 if failed else 0)
        elif kind == "counters":
            e = r.get("errors")
            if isinstance(e, (int, float)) and not isinstance(e, bool) and e >= 0:
                aux["errors"][path] = aux["errors"].get(path, 0) + int(e)
        elif kind == "wifi":
            for k, fn in (("low", min), ("high", max)):
                v = r.get(k)
                v = _opt(v[0]) if isinstance(v, (list, tuple)) and v else None
                if v is not None and 0 <= v <= 100:
                    cur = aux["q_min" if k == "low" else "q_max"]
                    aux["q_min" if k == "low" else "q_max"] = v if cur is None else fn(cur, v)
            b = r.get("bssid")
            if isinstance(b, str) and b:          # compared in memory only, never exported
                aux["bssid_minutes"] += 1
                if last_bssid is not None and b != last_bssid:
                    aux["bssid_changes"] += 1
                last_bssid = b
    sc.rows, sc.site_rows, sc.aux = nrows, site_rows, aux
    # derive per-hour, per-series and per-target totals from the per-hour-per-target accumulators
    for (h, path, kind, target), a in hourly_t.items():
        for d, key in ((sc.hourly, (h, path, kind)), (sc.kinds, (path, kind)), (sc.totals, (path, kind, target))):
            x = d.get(key)
            if x is None:
                x = d[key] = Acc()
            x.merge(a)
    if sc.fallback:
        sc.limits.append(("l.fallback", {}))
    if not sc.rows and not sc.outside:
        sc.limits.append(("l.no_rollups", {}))
    elif not sc.has_internet():
        sc.limits.append(("l.no_internet", {}))
    out_min = max((sum(a) for a in sc.outside.values()), default=0)
    if out_min:
        sc.limits.append(("l.outside", {"n": out_min, "dur_ms": out_min * MINUTE}))
    if nrows and site_rows < nrows:
        sc.limits.append(("l.site_unrecorded", {}))
    return sc


# ---------------------------------------------------------------------------------------
# Raw sample windows (bounded, merged, read once, reduced to tuples)
# ---------------------------------------------------------------------------------------

def _iter(db, s_ms: int, e_ms: int, **kw):
    fn = getattr(db, "iter_samples", None)
    if callable(fn):
        return fn(s_ms, e_ms, **kw)
    return iter(db.samples(s_ms, e_ms, limit=100_000, **kw))


# compact tuple fields
T, P, K, TG, C, B, ROLE, SITE, LOS, WAN = range(10)
_RAW_KINDS = frozenset(("internet", "gateway", "tcp", "dns", "system_dns", "https", "device", "router"))


def _compact(s: dict) -> tuple | None:
    k = s.get("kind")
    if k not in _RAW_KINDS:
        return None
    d = s.get("details") if isinstance(s.get("details"), dict) else {}
    role = str(d.get("role") or "Other")[:40] if k == "device" else None
    los = d.get("los") if k == "router" and isinstance(d.get("los"), bool) else None
    wan = d.get("wan")[:30] if k == "router" and isinstance(d.get("wan"), str) else None
    return (int(s.get("started_ms") or 0), str(s.get("path")), k, str(s.get("target")), classify(s),
            bool(s.get("baseline")), role, site_flag(s), los, wan)


def merge_windows(wins: list[tuple[int, int]]) -> list[list[int]]:
    out: list[list[int]] = []
    for s, e in sorted(wins):
        if e <= s:
            continue
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


class RawWindows:
    """Reads merged windows once (no kind/path filter: storage decodes whole minutes anyway)
    within a time budget, keeps compact tuples sorted by time."""

    def __init__(self, db, wins: list[tuple[int, int]], budget_ms: int):
        self.covered: list[tuple[int, int]] = []
        self.rows: list[tuple] = []
        self.skipped = 0
        left = budget_ms
        for s, e in merge_windows(wins):
            if e - s > left:
                self.skipped += 1
                continue
            left -= e - s
            for smp in _iter(db, s, e):
                c = _compact(smp)
                if c is not None:
                    self.rows.append(c)
            self.covered.append((s, e))
        self.rows.sort(key=lambda r: r[T])
        self.keys = [r[T] for r in self.rows]

    def has(self, s: int, e: int) -> bool:
        return any(a <= s and e <= b for a, b in self.covered)

    def between(self, s: int, e: int, path: str | None = None, kind: str | None = None):
        i = bisect.bisect_left(self.keys, s)
        j = bisect.bisect_left(self.keys, e)
        for r in self.rows[i:j]:
            if (path is None or r[P] == path) and (kind is None or r[K] == kind):
                yield r


def _refine(rows, path: str, clip: tuple[int, int]) -> list[Interruption]:
    out: list[Interruption] = []
    cur: Interruption | None = None
    last_ok = None
    for r in rows:
        t, cls = r[T], r[C]
        if cls == OK:
            if cur is not None:
                cur.end_ms = t
                out.append(cur)
                cur = None
            last_ok = t
        elif cls == UNK:
            if cur is not None:        # cannot say it stayed down through a gap / off-site
                out.append(cur)
                cur = None
            last_ok = None
        else:
            if cur is None:
                cur = Interruption(path, t, None, True, last_ok_ms=last_ok)
            cur.last_fail_ms = t
            cur.failed_checks += 1
    if cur is not None:
        out.append(cur)
    lo, hi = clip
    return [x for x in out if x.start_ms < hi and (x.end_ms or x.last_fail_ms or x.start_ms) >= lo]


def interruptions(db, sc: Scan, router_records=()) -> tuple[dict[str, list[Interruption]], dict]:
    """Confirmed interruptions per path with evidence. Edges and evidence come from individual
    checks where the reading budget allows, otherwise from minute summaries (marked)."""
    runs = {p: [(sc.minute_ms(a), sc.minute_ms(b)) for a, b in sc.runs(p, "internet", lambda v: bool(v & 2))]
            for p in PATHS}
    wins = [(s - PAD, e + PAD) for p in PATHS for s, e in runs[p] if e - s <= MAX_REFINE_SPAN]
    raw = RawWindows(db, wins, RAW_BUDGET) if wins else None
    stats = {"precise": 0, "minute_only": 0}
    out: dict[str, list[Interruption]] = {}
    for p in PATHS:
        found: list[Interruption] = []
        for s, e in runs[p]:
            if raw is not None and e - s <= MAX_REFINE_SPAN and raw.has(s - PAD, e + PAD):
                got = _refine(raw.between(s - PAD, e + PAD, p, "internet"), p, (sc.start_ms, sc.end_ms))
                if got:
                    found.extend(got)
                    continue
            found.append(Interruption(p, max(s, sc.start_ms), min(e, sc.end_ms), False,
                                      last_fail_ms=min(e, sc.end_ms)))
        found.sort(key=lambda x: x.start_ms)
        uniq: list[Interruption] = []
        for x in found:
            if uniq and uniq[-1].precise and x.precise and x.start_ms == uniq[-1].start_ms:
                continue
            uniq.append(x)
        for x in uniq:
            x.evidence = evidence(sc, x, raw, router_records)
            stats["precise" if x.evidence.get("precise") else "minute_only"] += 1
        out[p] = uniq
    if stats["minute_only"]:
        sc.limits.append(("l.minute_only", {"n": stats["minute_only"]}))
    return out, stats


def evidence(sc: Scan, it: Interruption, raw: RawWindows | None, router_records=()) -> dict:
    """Facts for one interruption: gateway, direct destinations, DNS, HTTPS, devices, WAN, site."""
    s = it.start_ms
    e = it.end_ms or it.last_fail_ms or (s + MINUTE)
    e = max(e, s + 1000)
    ev: dict[str, Any] = {"precise": False}
    other = "Wi-Fi" if it.path == "Ethernet" else "Ethernet"
    o_ok, o_fail, o_none = sc.state(other, "internet", s, e)
    ev["other_path"] = "down" if o_fail and not o_ok else "mixed" if o_fail else \
        "up" if o_ok else "nodata"
    outside_minutes = sc.outside_in(it.path, s - MINUTE, e + MINUTE)
    if it.precise and raw is not None and raw.has(s, e):
        ev["precise"] = True
        gw = [0, 0, 0]
        tcp: dict[str, list] = {}
        dns: dict[str, list] = {}
        https = [0, 0]
        dev: dict[str, list] = {}
        wan: dict[str, Any] = {}
        sites = set()
        for r in raw.between(s, e, it.path):
            k, cls = r[K], r[C]
            sites.add(r[SITE])
            unk, ok = cls == UNK, cls == OK
            if k == "gateway":
                gw[0 if ok else 2 if unk else 1] += 1
            elif k == "tcp" and not unk:
                t = tcp.setdefault(r[TG], [0, 0, False])
                t[0 if ok else 1] += 1
                t[2] = t[2] or r[B]
            elif k == "dns" and not unk:
                t = dns.setdefault(r[TG], [0, 0])
                t[0 if ok else 1] += 1
            elif k == "https" and not unk:
                https[0 if ok else 1] += 1
            elif k == "device" and not unk:
                t = dev.setdefault(r[ROLE], [0, 0])
                t[0 if ok else 1] += 1
            elif k == "router":
                if r[LOS] is not None:
                    wan["los"] = wan.get("los", False) or r[LOS]
                if r[WAN] is not None:
                    wan["wan"] = r[WAN]
        base = {t: v for t, v in tcp.items() if v[2]} or tcp
        ev.update(
            gateway={"ok": gw[0], "failed": gw[1], "unknown": gw[2]},
            direct={"targets": len(base),
                    "failed_targets": sum(1 for v in base.values() if v[1] and not v[0]),
                    "ok_targets": sum(1 for v in base.values() if v[0]),
                    "failed_checks": sum(v[1] for v in base.values())},
            dns={"targets": len(dns), "failed_targets": sum(1 for v in dns.values() if v[1] and not v[0])},
            https={"ok": https[0], "failed": https[1]},
            devices={r: {"ok": v[0], "failed": v[1]} for r, v in dev.items()},
            wan=wan)
        ev["site"] = "outside" if ("outside" in sites or outside_minutes) else \
            "confirmed" if sites == {"confirmed"} else "unconfirmed"
    else:
        g_ok, g_fail, g_none = sc.state(it.path, "gateway", s, e)
        i0, i1 = max(0, sc.index(s)), min(sc.minutes, sc.index(e - 1) + 1)
        tf = sc.tcp_fail.get(it.path)
        to = sc.tcp_ok.get(it.path)
        d_ok, d_fail, _ = sc.state(it.path, "dns", s, e)
        h_ok, h_fail, _ = sc.state(it.path, "https", s, e)
        ev.update(
            gateway_minutes={"ok": g_ok, "failed": g_fail, "unknown": g_none},
            direct={"failed_targets": max(tf[i0:i1], default=0) if tf else 0,
                    "ok_targets": max(to[i0:i1], default=0) if to else 0, "targets": None},
            dns_minutes={"ok": d_ok, "failed": d_fail},
            https_minutes={"ok": h_ok, "failed": h_fail})
        raw_sites = {r[SITE] for r in raw.between(s - MINUTE, e + MINUTE, it.path)} \
            if raw is not None and raw.has(s, e) else set()
        # summaries hold no positive site proof; raw checks can still show an off-site network
        ev["site"] = "outside" if outside_minutes or "outside" in raw_sites else "unknown"
    for r in router_records:
        if s - 10 * MINUTE <= r["ts_ms"] <= e + 10 * MINUTE:
            d = r.get("data") or {}
            w = ev.setdefault("wan", {})
            if isinstance(d.get("los"), bool):
                w["los"] = w.get("los", False) or d["los"]
            if isinstance(d.get("wan"), str):
                w["wan"] = d["wan"]
    ev["gateway_class"] = gateway_class(ev)
    return ev


def gateway_class(ev: dict) -> str:
    """'answered' | 'failed' | 'unknown' — whether the local gateway answered in the window."""
    if "gateway" in ev:
        g = ev["gateway"]
        if g["ok"] and not g["failed"]:
            return "answered"
        if g["failed"] and g["failed"] >= g["ok"]:
            return "failed"
        return "answered" if g["ok"] else "unknown"
    g = ev.get("gateway_minutes") or {}
    if g.get("ok") and not g.get("failed"):
        return "answered"
    if g.get("failed"):
        return "failed"
    return "unknown"


def isp_candidate(ev: dict) -> bool:
    """Gateway answered while >=2 independent destinations failed (none answering if precise),
    and nothing in the window was measured outside the expected site network."""
    d = ev.get("direct") or {}
    if ev.get("site") == "outside":
        return False
    if ev.get("gateway_class") != "answered" or (d.get("failed_targets") or 0) < 2:
        return False
    return not ev.get("precise") or not d.get("ok_targets")


# ---------------------------------------------------------------------------------------
# ONE bounded detail pass: radio, counters, percentiles, Windows events
# ---------------------------------------------------------------------------------------

COUNTER_KEYS = ("rx_errors", "tx_errors", "rx_discards", "tx_discards")


def _pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    k = (len(xs) - 1) * q / 100.0
    f = math.floor(k)
    c = min(len(xs) - 1, f + 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def detail(db, sc: Scan) -> dict:
    """Single iter_samples call over the whole period (<= DETAIL_FULL) or its last hour."""
    full = sc.end_ms - sc.start_ms <= DETAIL_FULL
    ws = sc.start_ms if full else max(sc.start_ms, sc.end_ms - DETAIL_EXCERPT)
    we = sc.end_ms
    radio = dict(samples=0, rssi_min=None, rssi_max=None, rssi_avg=None, quality_avg=None,
                 rx_mbps_avg=None, tx_mbps_avg=None, channels=[], bands=[], roams=0)
    r_sum = r_n = q_sum = q_n = rx_sum = tx_sum = rate_n = 0
    channels: set[int] = set()
    bands: set[str] = set()
    last_bssid = None
    prev: dict[str, dict[str, float]] = {}
    cnt: dict[str, dict] = {}
    lat: dict[tuple, array] = {}
    nlat = 0
    capped = False
    seen_ev: set = set()
    ev: list[dict] = []
    for s in _iter(db, ws, we):
        k = s.get("kind")
        d = s.get("details") if isinstance(s.get("details"), dict) else {}
        if k == "wifi" and s.get("path") == "Wi-Fi" and not is_outside(s):
            radio["samples"] += 1
            r = _opt(d.get("rssi_dbm"))
            if r is not None and -120 <= r <= 0:
                radio["rssi_min"] = r if radio["rssi_min"] is None else min(radio["rssi_min"], r)
                radio["rssi_max"] = r if radio["rssi_max"] is None else max(radio["rssi_max"], r)
                r_sum += r
                r_n += 1
            ch = d.get("channel")
            if isinstance(ch, int) and not isinstance(ch, bool) and 0 < ch < 300:
                channels.add(ch)
            b = d.get("band")
            if isinstance(b, str) and b in ("2.4", "5", "6", "2.4 GHz", "5 GHz", "6 GHz"):
                bands.add(b.replace(" GHz", ""))
            q = _opt(d.get("quality"))
            if q is not None and 0 <= q <= 100:
                q_sum += q
                q_n += 1
            rx, tx = _opt(d.get("rx_mbps")), _opt(d.get("tx_mbps"))
            if rx is not None and tx is not None and rx >= 0 and tx >= 0:
                rx_sum += rx
                tx_sum += tx
                rate_n += 1
            bssid = d.get("bssid")
            if isinstance(bssid, str) and bssid:       # compared in memory only
                if last_bssid is not None and bssid != last_bssid:
                    radio["roams"] += 1
                last_bssid = bssid
        elif k == "link" and s.get("path") in PATHS and not is_outside(s):
            sp = _opt(d.get("speed_mbps"))
            if sp is not None and sp > 0:
                c = cnt.setdefault(s["path"], dict(increase={x: 0 for x in COUNTER_KEYS}, speed_mbps=None,
                                                   duplex=None, counters=False))
                c["speed_mbps"] = sp
        elif k == "counters" and s.get("path") in PATHS and not is_outside(s):
            p = s["path"]
            c = cnt.setdefault(p, dict(increase={x: 0 for x in COUNTER_KEYS}, speed_mbps=None, duplex=None,
                                       counters=False))
            c["counters"] = True
            pv = prev.setdefault(p, {})
            for x in COUNTER_KEYS:
                v = _opt(d.get(x))
                if v is None:
                    continue
                if x in pv and v >= pv[x]:
                    c["increase"][x] += int(v - pv[x])
                pv[x] = v
            sp = _opt(d.get("speed_mbps"))
            if sp is not None and sp > 0:
                c["speed_mbps"] = sp
            dp = d.get("duplex")
            if isinstance(dp, str) and dp.lower() in ("full", "half"):
                c["duplex"] = dp.lower()
        elif k == "event" and full:
            if len(ev) < MAX_EVENTS:
                _add_event(ev, seen_ev, _opt(d.get("timestamp_ms")) or s.get("started_ms"), d)
        elif full and k in ("gateway", "tcp", "dns", "https") and classify(s) == OK:
            v = _opt(s.get("latency_ms"))
            if v is not None:
                if nlat >= MAX_PERCENTILE_VALUES:
                    capped = True
                else:
                    nlat += 1
                    lat.setdefault((str(s.get("path")), k), array("d")).append(v)
    radio.update(rssi_avg=r_sum / r_n if r_n else None, quality_avg=q_sum / q_n if q_n else None,
                 rx_mbps_avg=rx_sum / rate_n if rate_n else None,
                 tx_mbps_avg=tx_sum / rate_n if rate_n else None,
                 channels=sorted(channels), bands=sorted(bands))
    pct = {key: {q: _pct(sorted(v), q) for q in (50, 95, 99)} for key, v in lat.items()}
    if capped:
        sc.limits.append(("l.capped", {"what": "percentiles"}))
    if not full:
        sc.limits.append(("l.detail_window", {"start_ms": ws, "end_ms": we}))
        sc.limits.append(("l.percentiles", {}))
        sc.limits.append(("l.events_records", {}))
    return dict(window=(ws, we), full=full, radio=radio, counters=cnt, percentiles=pct, events=ev)


def events(db, sc: Scan, sample_events: list[dict]) -> list[dict]:
    """Windows events: event records (the long-range source) merged with sampled events."""
    seen = {(e["ts_ms"], e["provider"], e["event_id"]) for e in sample_events}
    out = list(sample_events)
    for r in records(db, "event", sc.start_ms, sc.end_ms, limit=MAX_EVENTS):
        data = r.get("data") or {}
        _add_event(out, seen, data.get("timestamp_ms") or r["ts_ms"], data)
    out = [e for e in out if sc.start_ms <= e["ts_ms"] < sc.end_ms]
    out.sort(key=lambda e: e["ts_ms"])
    return out


def _add_event(out, seen, ts, d):
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return
    eid = d.get("event_id")
    eid = int(eid) if isinstance(eid, (int, float)) and not isinstance(eid, bool) else None
    prov = d.get("provider") if isinstance(d.get("provider"), str) else ""
    cat = d.get("category") if isinstance(d.get("category"), str) else ""
    key = (ts, prov, eid)
    if key in seen:
        return
    seen.add(key)
    out.append(dict(ts_ms=ts, provider=prov[:120], event_id=eid, category=cat[:60]))


# ---------------------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------------------

def records(db, kind: str, start_ms: int, end_ms: int, limit: int = MAX_RECORDS) -> list[dict]:
    try:
        rows = db.records(kind, start_ms, end_ms, limit=limit)
    except TypeError:
        rows = db.records(kind, start_ms, end_ms)
    out = []
    for r in rows or ():
        try:
            ts = int(r["ts_ms"])
        except (KeyError, TypeError, ValueError):
            continue
        data = r.get("data") if isinstance(r.get("data"), dict) else {}
        out.append(dict(id=str(r.get("id", "")), kind=kind, ts_ms=ts, data=data))
    out.sort(key=lambda r: r["ts_ms"])
    return out


def incidents(db, start_ms: int, end_ms: int) -> list[dict]:
    """Incidents overlapping [start, end). Ongoing incidents that began earlier are included."""
    out = {}
    for r in records(db, "incident", 0, end_ms, limit=MAX_RECORDS):
        d = dict(r["data"])
        d.setdefault("id", r["id"])
        s = _opt(d.get("start_ms"))
        e = _opt(d.get("end_ms"))
        s = int(s) if s is not None else r["ts_ms"]
        if s >= end_ms or (e is not None and e < start_ms):
            continue
        d["start_ms"] = s
        d["end_ms"] = int(e) if e is not None else None
        out[str(d["id"])] = d       # newest version of the same id wins (records sorted by ts)
    return sorted(out.values(), key=lambda d: d["start_ms"])


# ---------------------------------------------------------------------------------------
# Staff ±5 min windows
# ---------------------------------------------------------------------------------------

def staff_windows(db, sc: Scan, stamps: list[int], span: int = 5 * MINUTE) -> list[dict | None]:
    """Measured state per path within ±span of each staff report, from individual checks.
    Windows are merged and read once within STAFF_BUDGET; a report outside the budget gets None.

    Each result: counts per path and check kind [ok, failed, unknown], the longest stretch
    without a usable Internet check per path (reported when > 2 min), exact Internet failure
    runs (first failed check, first successful check after it or None), and site flags seen.
    """
    stamps = stamps[:MAX_STAFF_WINDOWS]
    raw = RawWindows(db, [(ts - span, ts + span) for ts in stamps], STAFF_BUDGET) if stamps else None
    out: list[dict | None] = []
    for ts in stamps:
        s, e = ts - span, ts + span
        if raw is None or not raw.has(s, e):
            out.append(None)
            continue
        per: dict[str, dict] = {}
        inet: dict[str, list[tuple[int, int]]] = {}
        sites: dict[str, set] = {}
        for r in raw.between(s, e):
            path, k, cls = r[P], r[K], r[C]
            if k not in ("internet", "gateway", "device", "dns", "system_dns", "https"):
                continue
            key = "device:" + r[ROLE] if k == "device" else k
            c = per.setdefault(path, {}).setdefault(key, [0, 0, 0])
            c[cls] += 1
            sites.setdefault(path, set()).add(r[SITE])
            if k == "internet":
                inet.setdefault(path, []).append((r[T], cls))
        gaps, runs = {}, {}
        for path in PATHS:
            pts_all = inet.get(path, [])
            known = [t for t, o in pts_all if o != UNK]
            pts = [s] + known + [e]
            longest = max((b - a for a, b in zip(pts, pts[1:])), default=e - s)
            gaps[path] = longest if longest > 2 * MINUTE or not known else 0
            res, cur = [], None
            for t, o in pts_all:
                if o == OK:
                    if cur:
                        cur[1] = t
                        res.append(tuple(cur))
                        cur = None
                elif o == UNK:
                    if cur:
                        res.append(tuple(cur))
                        cur = None
                else:
                    if cur is None:
                        cur = [t, None, 0]
                    cur[2] += 1
            if cur:
                res.append(tuple(cur))
            runs[path] = res
        out.append(dict(start_ms=s, end_ms=e, counts=per, gaps=gaps, runs=runs,
                        outside={p: "outside" in v for p, v in sites.items()}))
    missing = sum(1 for w in out if w is None)
    if missing:
        sc.limits.append(("l.staff_budget", {"n": missing}))
    return out
