"""Time-weighted statistics for one series, interval algebra and robust baselines.

Coverage rule: a sample observed at t (started_ms) represents [t, t + span) where span is
the time to the next sample of the same series when that arrives within 1.5 intervals,
otherwise one interval. Time not represented by any qualified sample is unknown, never down.
"""
from __future__ import annotations

import math
from collections import deque
from typing import Iterable

from .common import FAIL, LATE, OK, UNK, classify, details, ts

SLACK = 1.5
MAX_LISTED = 200


def merge_intervals(intervals: Iterable[tuple[int, int]], gap_ms: int = 0) -> list[tuple[int, int]]:
    """Union of half-open intervals; neighbours closer than gap_ms are joined."""
    out: list[list[int]] = []
    for a, b in sorted((int(a), int(b)) for a, b in intervals if b > a):
        if out and a <= out[-1][1] + gap_ms:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def subtract_intervals(base: list[tuple[int, int]], cut: list[tuple[int, int]]) -> list[tuple[int, int]]:
    cut = merge_intervals(cut)
    out = []
    for a, b in base:
        cur = a
        for c, d in cut:
            if d <= cur or c >= b:
                continue
            if c > cur:
                out.append((cur, c))
            cur = max(cur, d)
            if cur >= b:
                break
        if cur < b:
            out.append((cur, b))
    return out


def total(intervals: Iterable[tuple[int, int]]) -> int:
    return sum(b - a for a, b in intervals)


def weighted_percentile(pairs: list[tuple[float, float]], q: float) -> float | None:
    """Percentile q in 0..100 of (value, weight) pairs; lower weighted median convention."""
    pairs = [(v, w) for v, w in pairs if w > 0 and v is not None and math.isfinite(v)]
    if not pairs:
        return None
    pairs.sort()
    goal = sum(w for _, w in pairs) * q / 100.0
    run = 0.0
    for v, w in pairs:
        run += w
        if run >= goal - 1e-9:
            return float(v)
    return float(pairs[-1][0])


NOMINAL_TICK_MS = 1000  # app.monitor loop cadence; a normal iteration is one tick apart


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def gap_interval(s: dict) -> tuple[int, int]:
    """Unknown (unobserved) interval for an app.monitor gap marker.

    Gap rows are point markers at detection time t (details.category + reason fields):
      restart / recording_resumed  previous_ms            -> [previous_ms, t]
      scheduler_stall              monotonic_delta_ms     -> [t - (delta - 1 tick), t]
      clock_adjustment             wall/monotonic deltas  -> [t - (monotonic delta - 1 tick), t]
                                   (the wall step itself is not unobserved time)
      scheduler_overrun            late_ms                -> [t - late_ms, t]
      anything else (worker_error, interface_discovery_error, busy) -> [t, t]
    Optional explicit details.start_ms/end_ms are honoured if a producer supplies them.
    """
    d = details(s)
    t = ts(s)
    if _num(d.get("start_ms")) is not None and _num(d.get("end_ms")) is not None:
        a, b = int(d["start_ms"]), int(d["end_ms"])
        return (a, b) if a <= b else (b, a)
    prev = _num(d.get("previous_ms"))
    if prev is not None and prev <= t:
        return int(prev), t
    cat = d.get("category")
    if cat in ("scheduler_stall", "clock_adjustment"):
        mono = _num(d.get("monotonic_delta_ms"))
        if mono is None and cat == "scheduler_stall":
            mono = _num(d.get("wall_delta_ms"))
        lost = max(0, int(mono - NOMINAL_TICK_MS)) if mono is not None else 0
        return t - lost, t
    late = _num(d.get("late_ms"))
    if late is not None and late > 0:
        return t - int(late), t
    return t, t


def segments(samples: list[dict], *, degraded_above_ms: float | None = None):
    """Yield (start, end, state, sample) with state up|degraded|down|unknown, plus gap cuts."""
    rows, gaps = [], []
    for s in samples:
        if s.get("kind") == "gap":
            g = gap_interval(s)
            if g:
                gaps.append(g)
            continue
        rows.append(s)
    rows.sort(key=lambda r: (ts(r), int(r.get("finished_ms") or 0), str(r.get("outcome"))))
    segs = []
    for i, s in enumerate(rows):
        t = ts(s)
        step = int(s.get("interval_ms") or 1000)
        nxt = ts(rows[i + 1]) if i + 1 < len(rows) else None
        end = nxt if nxt is not None and nxt - t <= step * SLACK else t + step
        if end <= t:
            continue
        c = classify(s)
        if c == FAIL and not s.get("baseline"):
            c = UNK
        if c == OK:
            lat = s.get("latency_ms")
            state = "degraded" if (degraded_above_ms is not None and lat is not None
                                   and lat > degraded_above_ms) else "up"
        elif c == LATE:
            state = "degraded"
        elif c == FAIL:
            state = "down"
        else:
            state = "unknown"
        segs.append((t, end, state, s))
    return segs, merge_intervals(gaps)


def statistics(samples: list[dict], start_ms: int, end_ms: int, *, merge_ms: int = 0,
               micro_ms: int = 5000, degraded_above_ms: float | None = None) -> dict:
    """Statistics for ONE series (one path/kind/target) over [start_ms, end_ms).

    availability = up+degraded time / known time; coverage = known time / window;
    loss = failed / (succeeded + failed) checks. Percentages 0..100 or None when unmeasured.
    """
    start_ms, end_ms = int(start_ms), int(end_ms)
    window = max(0, end_ms - start_ms)
    segs, gaps = segments(samples, degraded_above_ms=degraded_above_ms)
    by_state: dict[str, list[tuple[int, int]]] = {"up": [], "degraded": [], "down": [], "unknown": []}
    lat_pairs, lats = [], []
    counts = {"ok": 0, "late": 0, "failed": 0, "unknown": 0}
    targets = set()
    for a, b, state, s in segs:
        targets.add((s.get("path"), s.get("kind"), s.get("target")))
        t = ts(s)
        if start_ms <= t < end_ms:
            key = {"up": "ok", "degraded": "ok", "down": "failed", "unknown": "unknown"}[state]
            if s.get("outcome") == "LATE_RESPONSE" and state == "degraded":
                key = "late"
            counts[key] += 1
        a2, b2 = max(a, start_ms), min(b, end_ms)
        if b2 <= a2:
            continue
        for piece in subtract_intervals([(a2, b2)], gaps):
            by_state[state].append(piece)
            lat = s.get("latency_ms")
            if state in ("up", "degraded") and lat is not None:
                lat_pairs.append((float(lat), piece[1] - piece[0]))
        if state in ("up", "degraded") and s.get("latency_ms") is not None and start_ms <= t < end_ms:
            lats.append(float(s["latency_ms"]))
    up = total(merge_intervals(by_state["up"]))
    deg = total(merge_intervals(by_state["degraded"]))
    downs = merge_intervals(by_state["down"])
    down = total(downs)
    known = up + deg + down
    unknown = max(0, window - known)
    outages = merge_intervals(downs, merge_ms)
    tested = counts["ok"] + counts["late"] + counts["failed"]
    jitter = (sum(abs(lats[i] - lats[i - 1]) for i in range(1, len(lats))) / (len(lats) - 1)
              if len(lats) > 1 else None)
    return {
        "start_ms": start_ms, "end_ms": end_ms, "window_ms": window,
        "known_ms": known, "unknown_ms": unknown, "up_ms": up, "degraded_ms": deg,
        "downtime_ms": down,
        "availability": round(100.0 * (up + deg) / known, 4) if known else None,
        "coverage": round(100.0 * known / window, 4) if window else None,
        "loss": round(100.0 * counts["failed"] / tested, 4) if tested else None,
        "samples": sum(counts.values()), **counts,
        "p50": weighted_percentile(lat_pairs, 50), "p95": weighted_percentile(lat_pairs, 95),
        "p99": weighted_percentile(lat_pairs, 99),
        "mean": round(sum(lats) / len(lats), 3) if lats else None,
        "min": min(lats) if lats else None, "max": max(lats) if lats else None,
        "jitter": round(jitter, 3) if jitter is not None else None,
        "outages": len(outages), "longest_outage_ms": max((b - a for a, b in outages), default=0),
        "micro": sum(1 for a, b in outages if b - a < micro_ms),
        "outage_list": outages[:MAX_LISTED], "gap_ms": total(subtract_intervals(
            [(start_ms, end_ms)], [])) - total(subtract_intervals([(start_ms, end_ms)], gaps)),
        "series": len(targets), "mixed": len(targets) > 1,
    }


class RobustBaseline:
    """EWMA level with an EWMA of absolute deviation (MAD-like scale) and one-sided CUSUM.

    O(1) memory except a 31-value warm-up window used to seed with median/MAD. Outliers are
    winsorized to level +/- 4 scale before updating so a burst cannot drag the baseline.
    """

    def __init__(self, alpha: float = 0.05, warmup: int = 20, k: float = 0.5, h: float = 8.0,
                 floor_ms: float = 1.0, rel_floor: float = 0.05):
        self.alpha, self.warmup, self.k, self.h = alpha, warmup, k, h
        self.floor_ms, self.rel_floor = floor_ms, rel_floor
        self.seed: deque[float] = deque(maxlen=31)
        self.level: float | None = None
        self.scale = 0.0
        self.n = 0
        self.cusum = 0.0
        self.shift = False
        self.shift_since: int | None = None
        self.held = 0
        self.relearn = 900

    @property
    def ready(self) -> bool:
        return self.level is not None and self.n >= self.warmup

    def sigma(self) -> float:
        lvl = self.level or 0.0
        return max(1.4826 * self.scale, self.floor_ms, abs(lvl) * self.rel_floor)

    def reset(self) -> None:
        self.__init__(self.alpha, self.warmup, self.k, self.h, self.floor_ms, self.rel_floor)

    def z(self, x: float) -> float | None:
        return None if not self.ready else (x - self.level) / self.sigma()

    def update(self, x: float, t: int = 0) -> dict:
        """Feed one value; returns {'z','shift','started'} where started marks a new shift."""
        self.n += 1
        if self.level is None:
            self.seed.append(x)
            if len(self.seed) >= min(self.warmup, 31):
                vals = sorted(self.seed)
                med = vals[len(vals) // 2]
                self.level = med
                self.scale = sorted(abs(v - med) for v in vals)[len(vals) // 2]
            return {"z": None, "shift": False, "started": False}
        sig = self.sigma()
        z = (x - self.level) / sig
        started = False
        self.cusum = max(0.0, self.cusum + min(z, 6.0) - self.k)
        if not self.shift and self.cusum > self.h and self.n >= self.warmup:
            self.shift, self.shift_since, started = True, t, True
        elif self.shift and self.cusum < self.h / 4:
            self.shift, self.shift_since = False, None
        # Hold the baseline while a shift is active so a step is not absorbed as normal.
        if self.shift:
            self.held = getattr(self, "held", 0) + 1
            if self.held >= self.relearn:
                # A persistent step becomes the new normal after relearn samples.
                keep = (self.alpha, self.warmup, self.k, self.h, self.floor_ms, self.rel_floor)
                self.__init__(*keep)
                self.relearned = True
            return {"z": z, "shift": True, "started": started}
        self.held = 0
        if not self.shift:
            xc = min(max(x, self.level - 4 * sig), self.level + 4 * sig)
            dev = abs(xc - self.level)
            self.level += self.alpha * (xc - self.level)
            self.scale += self.alpha * (dev - self.scale)
        return {"z": z, "shift": self.shift, "started": started}

    def to_dict(self) -> dict:
        return {"level": self.level, "sigma": self.sigma() if self.level is not None else None,
                "n": self.n, "cusum": round(self.cusum, 3), "shift": self.shift}
