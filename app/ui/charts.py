"""Synchronized native time-series charts (pure PySide6 / QPainter).

``ChartPanel(action)`` draws up to six stacked panels that share one time axis:
gateway / tcp / dns latency (ms), packet loss and Wi-Fi signal (%), throughput (Mbps).

Contract (see team board "Charts, reporting and persistence"):
    panel.refresh(view)           view['series'][metric][path] = [(utc_ms, float|None), ...]
                                  view['start_ms'], view['end_ms']  timeline range (parent owns it)
                                  view['incidents'|'staff'|'changes'] marker records
                                  view['endpoints'] = {kind: {target: {path: [(utc_ms, v|None)]}}}  optional
    panel.set_cursor(utc_ms|None) external (replay) cursor
    action('range',  {'start_ms', 'end_ms', 'seconds'})   only on explicit "set timeline to selection"
    action('export', {'start_ms', 'end_ms'})              selection (or visible window when none)

A ``None`` value is a gap and is never interpolated, filled or turned into a number. Gaps are
kept through down-sampling (min/max/first/last per pixel column, runs split at every gap).
"""
from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timezone, tzinfo
from typing import Any, Callable, Iterable, Sequence

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (QAction, QBrush, QColor, QFont, QFontMetrics, QPainter,
                           QPainterPath, QPen, QPixmap, QPolygonF, QRegion)
from PySide6.QtWidgets import (QHBoxLayout, QMenu, QPushButton, QScrollArea, QSizePolicy,
                               QToolButton, QToolTip, QVBoxLayout, QWidget)

try:  # pragma: no cover - tzdata is bundled on the target machine
    from zoneinfo import ZoneInfo
    DISPLAY_TZ: tzinfo = ZoneInfo("Europe/Sarajevo")
except Exception:  # pragma: no cover
    DISPLAY_TZ = timezone.utc

# --------------------------------------------------------------------------- palette
PALETTE = {
    "bg": "#0B1018", "plot": "#080B11", "card": "#101620", "grid": "#192331",
    "border": "#222D3C", "border2": "#354156",
    "text": "#F2F5FA", "text2": "#A4B0C2", "text3": "#79899F",
    "ok": "#36D399", "warn": "#F5B84B", "crit": "#FF626B", "internet": "#4CC9D9",
    "sel": "#579DFF",
}
PATH_COLORS = {"Ethernet": "#579DFF", "Wi-Fi": "#A78BFA", "System": "#4CC9D9"}
FALLBACK_COLORS = ("#4CC9D9", "#36D399", "#F5B84B", "#FF8FA3")
PATH_ORDER = ("Ethernet", "Wi-Fi", "System")


def _c(name: str, alpha: int | None = None) -> QColor:
    col = QColor(PALETTE.get(name, name))
    if alpha is not None:
        col.setAlpha(alpha)
    return col


def path_color(path: str) -> QColor:
    if path in PATH_COLORS:
        return QColor(PATH_COLORS[path])
    return QColor(FALLBACK_COLORS[sum(map(ord, path)) % len(FALLBACK_COLORS)])


# --------------------------------------------------------------------------- panels / text
@dataclass(frozen=True)
class PanelSpec:
    key: str
    title: str
    unit: str
    latency: bool = False       # None means a failed probe (shown as failure) rather than "no data"
    fixed_max: float | None = None
    floor_max: float = 1.0      # smallest y-axis top


PANEL_SPECS: dict[str, PanelSpec] = {
    "gateway": PanelSpec("gateway", "Gateway latency", "ms", True),
    "tcp": PanelSpec("tcp", "Internet latency (TCP)", "ms", True),
    "dns": PanelSpec("dns", "DNS resolution", "ms", True),
    "loss": PanelSpec("loss", "Packet loss", "%", False, None, 5.0),
    "signal": PanelSpec("signal", "Wi-Fi signal", "%", False, 100.0, 100.0),
    "throughput": PanelSpec("throughput", "Throughput", "Mbps", False),
}
PANEL_ORDER = tuple(PANEL_SPECS)

_T = {
    "en": {
        "gateway": "Gateway latency", "tcp": "Internet latency (TCP)", "dns": "DNS resolution",
        "loss": "Packet loss", "signal": "Wi-Fi signal", "throughput": "Throughput",
        "nodata": "No samples in this range", "targets": "Targets", "markers": "Markers",
        "aggregate": "Aggregate", "pct": "P50/95/99", "reset": "Reset", "export": "Export",
        "zoomsel": "Zoom", "setrange": "Set timeline to selection", "clear": "Clear selection",
        "zin": "Zoom in (Ctrl+wheel)", "zout": "Zoom out (Ctrl+wheel)",
        "reset_tip": "Reset zoom and selection (Home)", "export_tip": "Export the selected time range",
        "zoom_tip": "Zoom to selection (Enter)", "pct_tip": "Show P50 / P95 / P99 of the visible samples",
        "incident": "Incident", "maintenance": "Maintenance", "staff": "Staff", "change": "Change",
        "gap_fail": "no successful sample (timeout, failure or unknown)", "gap_none": "no data",
        "nosamples": "no samples", "gaponly": "Only gaps (no valid values) in this range", "selection": "Selection", "zoomed": "Zoom", "open": "ongoing",
        "avg": "avg", "max": "max", "replay": "Replay", "range_tip": "Drag: select · Shift/middle-drag or axis: pan · Ctrl+wheel: zoom",
        "legend_tip": "Click: show/hide · Ctrl+click: only this path",
        "tz": "Europe/Sarajevo", "time": "Time", "status": "Status", "domain": "Domain",
        "unverified_gap": "gap", "samples": "samples",
    },
    "bs": {
        "gateway": "Latencija gatewaya", "tcp": "Latencija interneta (TCP)", "dns": "DNS razrješenje",
        "loss": "Gubitak paketa", "signal": "Wi-Fi signal", "throughput": "Propusnost",
        "nodata": "Nema uzoraka u ovom rasponu", "targets": "Ciljevi", "markers": "Oznake",
        "aggregate": "Zbirno", "pct": "P50/95/99", "reset": "Poništi", "export": "Izvezi",
        "zoomsel": "Zumiraj", "setrange": "Postavi vremensku liniju na izbor", "clear": "Očisti izbor",
        "zin": "Uvećaj (Ctrl+točkić)", "zout": "Umanji (Ctrl+točkić)",
        "reset_tip": "Poništi zum i izbor (Home)", "export_tip": "Izvezi odabrani vremenski raspon",
        "zoom_tip": "Zumiraj na izbor (Enter)", "pct_tip": "Prikaži P50 / P95 / P99 vidljivih uzoraka",
        "incident": "Incident", "maintenance": "Održavanje", "staff": "Osoblje", "change": "Promjena",
        "gap_fail": "nema uspješnog uzorka (istek, kvar ili nepoznato)", "gap_none": "nema podataka",
        "nosamples": "nema uzoraka", "gaponly": "Samo praznine (nema valjanih vrijednosti) u ovom rasponu", "selection": "Izbor", "zoomed": "Zum", "open": "u toku",
        "avg": "prosj.", "max": "maks.", "replay": "Reprodukcija", "range_tip": "Povuci: izbor · Shift/srednja tipka ili osa: pomjeranje · Ctrl+točkić: zum",
        "legend_tip": "Klik: prikaži/sakrij · Ctrl+klik: samo ovaj put",
        "tz": "Europe/Sarajevo", "time": "Vrijeme", "status": "Stanje", "domain": "Područje",
        "unverified_gap": "praznina", "samples": "uzoraka",
    },
}

MARKER_KINDS = ("incident", "maintenance", "staff", "change")
MARKER_COLORS = {"incident": "crit", "maintenance": "warn", "staff": "text", "change": "internet"}

MIN_SPAN_MS = 2_000
MIN_ROW = 36
GUTTER = 36
RGUTTER = 8
LANE_H = 12
AXIS_H = 18
ROW_GAP = 3


# --------------------------------------------------------------------------- pure helpers
def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def normalize_points(points: Iterable[Any] | None) -> tuple[list[int], list[float | None]]:
    """(utc_ms, value|None) pairs -> ascending parallel lists. Bad values become gaps, bad
    timestamps are dropped, duplicate timestamps keep the last value."""
    ts: list[int] = []
    vs: list[float | None] = []
    if not points:
        return ts, vs
    pairs = []
    ordered = True
    last = None
    for p in points:
        try:
            t = _num(p[0])
        except (TypeError, IndexError, KeyError):
            continue
        if t is None:
            continue
        t = int(t)
        v = _num(p[1]) if len(p) > 1 else None
        if last is not None and t < last:
            ordered = False
        last = t
        pairs.append((t, v))
    if not ordered:
        pairs.sort(key=lambda x: x[0])
    for t, v in pairs:
        if ts and ts[-1] == t:
            vs[-1] = v
        else:
            ts.append(t)
            vs.append(v)
    return ts, vs


def median_step(ts: Sequence[int]) -> int:
    if len(ts) < 2:
        return 0
    d = sorted(b - a for a, b in zip(ts, ts[1:]) if b > a)
    return d[len(d) // 2] if d else 0


@dataclass
class Decimated:
    runs: list[list[tuple[int, float]]] = field(default_factory=list)   # contiguous good samples
    failed: list[tuple[int, int]] = field(default_factory=list)         # None samples (start,end)
    nodata: list[tuple[int, int]] = field(default_factory=list)         # silent time gaps
    bands: list[list[tuple[int, float, float]] | None] = field(default_factory=list)  # per run: (column, min, max) when dense
    vmax: float | None = None
    vmin: float | None = None
    count: int = 0


def decimate(ts: Sequence[int], vs: Sequence[float | None], t0: int, t1: int, cols: int,
             gap_ms: int, step_ms: int = 0) -> Decimated:
    """Peak-preserving reduction of the visible window to ~4 points per pixel column.

    * runs are split at every None sample and at every silent gap longer than ``gap_ms``;
    * each pixel column of a long run keeps first, min, max and last sample (in time order);
    * failure (None) intervals and silent gaps are returned explicitly, never merged away.
    """
    out = Decimated()
    n = len(ts)
    if n == 0 or t1 <= t0:
        return out
    cols = max(int(cols), 1)
    lo = max(bisect_left(ts, t0) - 1, 0)
    hi = min(bisect_right(ts, t1) + 1, n)
    cur: list[int] = []
    runs_idx: list[list[int]] = []
    fail_start: int | None = None
    last_none = 0
    step = max(step_ms, 1)
    for i in range(lo, hi):
        t = ts[i]
        v = vs[i]
        if v is None:
            if cur:
                runs_idx.append(cur)
                cur = []
            if fail_start is None:
                fail_start = t
            last_none = t
            continue
        if fail_start is not None:
            end = min(t, last_none + step)
            out.failed.append((fail_start, max(end, fail_start)))
            if t - last_none > gap_ms:
                out.nodata.append((last_none + step, t))
            fail_start = None
        elif cur and t - ts[cur[-1]] > gap_ms:
            out.nodata.append((ts[cur[-1]], t))
            runs_idx.append(cur)
            cur = []
        cur.append(i)
        out.count += 1
    if cur:
        runs_idx.append(cur)
    if fail_start is not None:
        out.failed.append((fail_start, last_none + step))
    span = max(t1 - t0, 1)
    vmax = vmin = None
    for run in runs_idx:
        band = None
        if len(run) <= cols * 2:
            keep = run
        else:
            # dense: first/min/max/last per pixel column (+ a per-column min/max band for drawing)
            keep = []
            band = []
            cb = None
            first = last = mn = mx = 0
            for i in run:
                b = int((ts[i] - t0) * cols / span)
                v = vs[i]
                if b != cb:
                    if cb is not None:
                        keep.extend(sorted({first, mn, mx, last}))
                        band.append((cb, vs[mn], vs[mx]))
                    cb = b
                    first = last = mn = mx = i
                else:
                    last = i
                    if v < vs[mn]:
                        mn = i
                    if v > vs[mx]:
                        mx = i
            keep.extend(sorted({first, mn, mx, last}))
            band.append((cb, vs[mn], vs[mx]))
        pts = [(ts[i], vs[i]) for i in keep]
        out.runs.append(pts)
        out.bands.append(band)
        for t, v in pts:
            if t0 <= t <= t1:
                if vmax is None or v > vmax:
                    vmax = v
                if vmin is None or v < vmin:
                    vmin = v
    out.vmax, out.vmin = vmax, vmin
    return out


def percentile(sorted_vals: Sequence[float], p: float) -> float | None:
    """Nearest-rank percentile of an ascending list (None when empty)."""
    if not sorted_vals:
        return None
    k = max(int(math.ceil(p / 100.0 * len(sorted_vals))), 1)
    return sorted_vals[min(k, len(sorted_vals)) - 1]


def window_values(ts: Sequence[int], vs: Sequence[float | None], a: int, b: int) -> list[float]:
    lo, hi = bisect_left(ts, a), bisect_right(ts, b)
    return [v for v in vs[lo:hi] if v is not None]


def nearest_index(ts: Sequence[int], t: float) -> int | None:
    if not ts:
        return None
    i = bisect_left(ts, t)
    if i <= 0:
        return 0
    if i >= len(ts):
        return len(ts) - 1
    return i if ts[i] - t < t - ts[i - 1] else i - 1


def nice_ceil(x: float) -> float:
    if x <= 0:
        return 1.0
    e = 10 ** math.floor(math.log10(x))
    for m in (1, 2, 2.5, 5, 10):
        if x <= m * e + 1e-12:
            return m * e
    return 10 * e


def fmt_num(v: float, digits: int | None = None) -> str:
    if digits is not None:
        return f"{v:.{digits}f}"
    a = abs(v)
    if a >= 1000:
        return f"{v:,.0f}".replace(",", " ")
    if a >= 100:
        return f"{v:.0f}"
    if a >= 10:
        return f"{v:.1f}"
    return f"{v:.2f}" if a < 1 and a != 0 else f"{v:.1f}"


def fmt_value(v: float | None, unit: str) -> str:
    if v is None:
        return "—"
    if unit == "ms" and abs(v) >= 1000:
        return f"{v / 1000:.2f} s"
    return f"{fmt_num(v)} {unit}"


def fmt_duration(ms: float) -> str:
    s = max(ms, 0) / 1000.0
    if s < 10:
        return f"{s:.1f} s"
    if s < 60:
        return f"{s:.0f} s"
    m, sec = divmod(int(round(s)), 60)
    if m < 60:
        return f"{m} min {sec:02d} s" if sec else f"{m} min"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} h {m:02d} min" if m else f"{h} h"
    d, h = divmod(h, 24)
    return f"{d} d {h} h" if h else f"{d} d"


def local_dt(ms: float, tz: tzinfo = DISPLAY_TZ) -> datetime:
    return datetime.fromtimestamp(ms / 1000.0, tz)


def fmt_clock(ms: float, tz: tzinfo = DISPLAY_TZ, seconds: bool = True, date: bool = False,
              millis: bool = False) -> str:
    d = local_dt(ms, tz)
    s = d.strftime("%H:%M:%S" if seconds else "%H:%M")
    if millis:
        s += f".{d.microsecond // 1000:03d}"
    return d.strftime("%d.%m. ") + s if date else s


_TICK_STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600,
               43200, 86400, 172800, 604800]


def time_ticks(t0: int, t1: int, max_ticks: int, tz: tzinfo = DISPLAY_TZ) -> tuple[list[int], int]:
    """Tick instants (UTC ms) aligned to local wall-clock multiples and the step in seconds."""
    span_s = max((t1 - t0) / 1000.0, 0.001)
    want = max(max_ticks, 2)
    step = _TICK_STEPS[-1]
    for s in _TICK_STEPS:
        if span_s / s <= want:
            step = s
            break
    else:
        step = int(math.ceil(span_s / want / 86400)) * 86400
    if step < 1:
        step = 1
    off = local_dt(t0, tz).utcoffset()
    off_ms = int(off.total_seconds() * 1000) if off else 0
    ticks = []
    step_ms = step * 1000
    k = math.ceil((t0 + off_ms) / step_ms)
    for _ in range(400):
        local = k * step_ms
        t = local - off_ms
        o = local_dt(t, tz).utcoffset()           # correct across DST changes
        o_ms = int(o.total_seconds() * 1000) if o else 0
        t = local - o_ms
        if t > t1:
            break
        if t >= t0:
            if 3600 <= step < 86400:               # nonexistent local hour on a DST day: skip, don't mislabel
                ld = local_dt(t, tz)
                if ld.minute or ld.hour % (step // 3600):
                    k += 1
                    continue
            ticks.append(int(t))
        k += 1
    return ticks, step


def nice_ticks(top: float, rows_h: float) -> list[float]:
    return [0.0, top / 2.0, top] if rows_h >= 56 else [0.0, top]


# --------------------------------------------------------------------------- markers
@dataclass(frozen=True)
class Marker:
    kind: str                  # incident | maintenance | staff | change
    start_ms: int
    end_ms: int | None         # None: instantaneous (or ongoing when ``ongoing``)
    label: str
    detail: tuple[str, ...] = ()
    ongoing: bool = False
    ident: str = ""


_LABEL_KEYS = ("title", "summary", "action", "note", "message", "description", "name", "text", "reason")


def _unwrap(rec: Any) -> dict | None:
    if not isinstance(rec, dict):
        return None
    data = rec.get("data")
    if isinstance(data, dict) and "ts_ms" in rec:
        merged = dict(data)
        merged.setdefault("id", rec.get("id"))
        merged.setdefault("ts_ms", rec.get("ts_ms"))
        merged.setdefault("_kind", rec.get("kind"))
        return merged
    return rec


def _int(v: Any) -> int | None:
    f = _num(v)
    return None if f is None else int(f)


def _label(d: dict) -> str:
    for k in _LABEL_KEYS:
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _is_maintenance(d: dict) -> bool:
    if str(d.get("_kind", "")).lower().startswith("maint"):
        return True
    for k in ("type", "category", "kind", "class"):
        v = d.get(k)
        if isinstance(v, str) and "maint" in v.lower():
            return True
    return bool(d.get("maintenance"))


def collect_markers(view: dict, lo: int, hi: int, limit: int = 400) -> list[Marker]:
    """Marker overlays from view['incidents'|'staff'|'changes'] (+ optional view['maintenance'])."""
    out: list[Marker] = []
    now = _int(view.get("now_ms")) or hi

    def add(kind: str, d: dict, start: int | None, end: int | None, ongoing: bool, detail: list[str]):
        if start is None:
            return
        e = end if end is not None else None
        if (e if e is not None else start) < lo or start > hi:
            return
        out.append(Marker(kind, start, e, _label(d), tuple(x for x in detail if x), ongoing,
                          str(d.get("id") or "")))

    for rec in view.get("incidents") or ():
        d = _unwrap(rec)
        if not d:
            continue
        start = _int(d.get("start_ms")) or _int(d.get("ts_ms"))
        end = _int(d.get("end_ms"))
        ongoing = end is None
        detail = [str(d.get(k)) for k in ("domain", "status", "confidence") if d.get(k)]
        add("incident", d, start, end if end is not None else max(now, start or 0), ongoing, detail)
    for key, default in (("staff", "staff"), ("changes", "change"), ("maintenance", "maintenance")):
        for rec in view.get(key) or ():
            d = _unwrap(rec)
            if not d:
                continue
            start = _int(d.get("ts_ms")) or _int(d.get("start_ms"))
            if start is None:
                continue
            end = _int(d.get("end_ms"))
            if end is None:
                dur = _num(d.get("duration_ms"))
                if dur is None and _num(d.get("duration_s")) is not None:
                    dur = _num(d.get("duration_s")) * 1000
                if dur is None and _num(d.get("minutes")) is not None:
                    dur = _num(d.get("minutes")) * 60000
                end = start + int(dur) if dur and dur > 0 else None
            kind = "maintenance" if (default == "maintenance" or (default == "change" and _is_maintenance(d))) else default
            detail = [str(d.get(k)) for k in ("who", "person", "staff", "device", "status") if d.get(k)]
            add(kind, d, start, end, False, detail)
    out.sort(key=lambda m: m.start_ms)
    return out[-limit:]


# --------------------------------------------------------------------------- series store
class _Series:
    __slots__ = ("path", "raw", "ts", "vs", "step", "gap_ms", "_cache", "_pcache", "_scache")

    def __init__(self, path: str, points: Iterable[Any] | None):
        self.path = path
        self.raw = list(points) if points else []      # kept to detect unchanged input on refresh
        self.ts, self.vs = normalize_points(self.raw)
        self.step = median_step(self.ts)
        # silence longer than 4 typical intervals (min 3 s) is a data gap, not a slow line
        self.gap_ms = max(self.step * 4, 3000)
        self._cache: dict = {}
        self._pcache: dict = {}
        self._scache: dict = {}

    def __len__(self) -> int:
        return len(self.ts)

    def decimated(self, t0: int, t1: int, cols: int) -> Decimated:
        key = (t0, t1, cols)
        d = self._cache.get(key)
        if d is None:
            if len(self._cache) > 6:
                self._cache.clear()
            d = self._cache[key] = decimate(self.ts, self.vs, t0, t1, cols, self.gap_ms, self.step)
        return d

    def percentiles(self, t0: int, t1: int) -> dict[int, float]:
        key = (t0, t1)
        r = self._pcache.get(key)
        if r is None:
            if len(self._pcache) > 6:
                self._pcache.clear()
            vals = sorted(window_values(self.ts, self.vs, t0, t1))
            r = {p: v for p in (50, 95, 99) if (v := percentile(vals, p)) is not None}
            self._pcache[key] = r
        return r

    def summary(self, a: int, b: int) -> tuple[float, float, float] | None:
        key = (a, b)
        if key in self._scache:
            return self._scache[key]
        vals = window_values(self.ts, self.vs, a, b)
        r = (min(vals), sum(vals) / len(vals), max(vals)) if vals else None
        if len(self._scache) > 4:
            self._scache.clear()
        self._scache[key] = r
        return r

    def at(self, t: float, tol_ms: float) -> tuple[str, float | None, int | None]:
        """('value'|'gap'|'none', value, sample_ms) of the sample nearest t within tol_ms."""
        i = nearest_index(self.ts, t)
        if i is None or abs(self.ts[i] - t) > tol_ms:
            return "none", None, None
        v = self.vs[i]
        return ("gap", None, self.ts[i]) if v is None else ("value", v, self.ts[i])

    def last(self, a: int, b: int) -> tuple[float, int] | None:
        hi = bisect_right(self.ts, b)
        lo = bisect_left(self.ts, a)
        for i in range(hi - 1, lo - 1, -1):
            if self.vs[i] is not None:
                return self.vs[i], self.ts[i]
        return None


class _Panel:
    def __init__(self, spec: PanelSpec):
        self.spec = spec
        self.series: dict[str, _Series] = {}
        self.target: str | None = None       # None = aggregate series from view['series']
        self.series_target: str | None = None  # target the current series were built for


def _sort_paths(paths: Iterable[str]) -> list[str]:
    ps = list(dict.fromkeys(paths))
    return sorted(ps, key=lambda p: (PATH_ORDER.index(p) if p in PATH_ORDER else 99, p))


def _abbr(path: str) -> str:
    return "Eth" if path == "Ethernet" else path if len(path) <= 8 else path[:7] + "…"


# --------------------------------------------------------------------------- canvas
class _Canvas(QWidget):
    hovered = Signal(object)
    selectionChanged = Signal(object)
    viewChanged = Signal(object, object)
    requestRange = Signal(object, object)
    requestExport = Signal(object, object)

    def __init__(self, panel_keys: Sequence[str], parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.panels = [_Panel(PANEL_SPECS[k]) for k in panel_keys if k in PANEL_SPECS]
        self.lang = "en"
        self.tz: tzinfo = DISPLAY_TZ
        self.full = (0, 1)
        self.view = (0, 1)
        self.pinned_end = False
        self.selection: tuple[int, int] | None = None
        self.hover_t: int | None = None
        self.hover_row: int | None = None
        self.cursor_ms: int | None = None
        self.hidden_paths: set[str] = set()
        self.show_pct = False
        self.show_markers = {k: True for k in MARKER_KINDS}
        self.markers: list[Marker] = []
        self.wheel_zoom = False
        self._drag: tuple | None = None
        self._rowinfo: list[tuple[QRectF, float]] = []
        self._pm: QPixmap | None = None
        self._pm_key: tuple = ()
        self._ver = 0
        self._tip_row: int | None = None
        self.static_renders = 0
        self._paths_visible: list[str] = []
        self._ticks_step = 1
        self._glyphs: list[tuple[QRectF, Marker]] = []
        self.setMinimumHeight(self.min_height())
        f = QFont("Segoe UI")
        f.setPixelSize(10)
        self.f_small = f
        t = QFont("Segoe UI")
        t.setPixelSize(11)
        t.setWeight(QFont.Weight.DemiBold)
        self.f_title = t
        m = QFont("Consolas")
        m.setPixelSize(10)
        self.f_mono = m
        self.fm_title = QFontMetrics(t)
        self.fm_mono = QFontMetrics(m)
        self.fm_small = QFontMetrics(f)

    # ---- text
    def tr_(self, key: str) -> str:
        return _T.get(self.lang, _T["en"]).get(key) or _T["en"].get(key, key)

    # ---- geometry helpers
    def min_height(self) -> int:
        return len(self.panels) * MIN_ROW + AXIS_H + 4 + (LANE_H if self._lane_on() else 0)

    def sizeHint(self) -> QSize:
        return QSize(640, len(self.panels) * 64 + AXIS_H + LANE_H)

    def minimumSizeHint(self) -> QSize:
        return QSize(320, self.min_height())

    def _lane_on(self) -> bool:
        v0, v1 = self.view
        return any(self.show_markers.get(m.kind) and (m.end_ms or m.start_ms) >= v0 and m.start_ms <= v1
                   for m in self.markers)

    def _plot_x(self) -> tuple[float, float]:
        return float(GUTTER), float(max(self.width() - RGUTTER, GUTTER + 40))

    def _rows(self) -> list[QRectF]:
        x0, x1 = self._plot_x()
        lane = LANE_H if self._lane_on() else 0
        n = max(len(self.panels), 1)
        avail = self.height() - lane - AXIS_H - 2
        rh = max(float(MIN_ROW), avail / n)
        return [QRectF(x0, lane + i * rh + 1, x1 - x0, rh - ROW_GAP) for i in range(len(self.panels))]

    def _x(self, t: float) -> float:
        x0, x1 = self._plot_x()
        v0, v1 = self.view
        return x0 + (t - v0) / max(v1 - v0, 1) * (x1 - x0)

    def _t(self, x: float) -> float:
        x0, x1 = self._plot_x()
        v0, v1 = self.view
        return v0 + (x - x0) / max(x1 - x0, 1) * (v1 - v0)

    def _ms_per_px(self) -> float:
        x0, x1 = self._plot_x()
        return (self.view[1] - self.view[0]) / max(x1 - x0, 1)

    def visible_paths(self) -> list[str]:
        ps = []
        for p in self.panels:
            ps.extend(p.series)
        return [p for p in _sort_paths(ps) if p not in self.hidden_paths]

    # ---- view operations
    def set_full(self, a: int, b: int) -> None:
        if b <= a:
            b = a + 1000
        self.full = (a, b)

    def set_view(self, a: float, b: float, *, user: bool = True) -> None:
        f0, f1 = self.full
        span = min(max(b - a, min(MIN_SPAN_MS, f1 - f0)), f1 - f0)
        a = max(f0, min(a, f1 - span))
        b = a + span
        a, b = int(round(a)), int(round(b))
        if (a, b) == self.view:
            return
        self.view = (a, b)
        if user:
            self.pinned_end = b >= f1 - 1000 and (b - a) < (f1 - f0) - 1
        self.viewChanged.emit(a, b)
        self.update()

    def zoomed(self) -> bool:
        return (self.view[1] - self.view[0]) < (self.full[1] - self.full[0]) - 1

    def zoom(self, factor: float, center: float | None = None) -> None:
        a, b = self.view
        c = center if center is not None else (a + b) / 2
        frac = (c - a) / max(b - a, 1)
        span = (b - a) * factor
        self.set_view(c - frac * span, c + (1 - frac) * span)

    def pan(self, dt_ms: float) -> None:
        a, b = self.view
        self.set_view(a + dt_ms, b + dt_ms)

    def reset_view(self) -> None:
        self.pinned_end = False
        self.view = self.full
        self.selection = None
        self.selectionChanged.emit(None)
        self.viewChanged.emit(*self.view)
        self.update()

    def set_selection(self, sel: tuple[int, int] | None) -> None:
        if sel is not None:
            a, b = sorted((int(sel[0]), int(sel[1])))
            a, b = max(a, self.full[0]), min(b, self.full[1])
            sel = (a, b) if b > a else None
        if sel != self.selection:
            self.selection = sel
            self.selectionChanged.emit(sel)
        self.update()

    # ---- painting
    def invalidate(self) -> None:
        """Drop the cached static layer (data, scale, range, theme or visibility changed)."""
        self._ver += 1
        self._pm = None

    def _static_key(self) -> tuple:
        return (self.width(), self.height(), round(self.devicePixelRatioF(), 3), self.view, self.full,
                self._ver, frozenset(self.hidden_paths), self.show_pct,
                tuple(self.show_markers.values()), self.lang, str(self.tz))

    def _static_layer(self):
        """QPixmap with everything that does not depend on pointer, selection or replay cursor."""
        key = self._static_key()
        if self._pm is not None and self._pm_key == key:
            return self._pm
        dpr = self.devicePixelRatioF()
        pm = QPixmap(max(int(self.width() * dpr), 1), max(int(self.height() * dpr), 1))
        pm.setDevicePixelRatio(dpr)
        pm.fill(_c("bg"))
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rows = self._rows()
        v0, v1 = self.view
        x0, x1 = self._plot_x()
        cols = max(int(x1 - x0), 1)
        ticks, step_s = time_ticks(v0, v1, max(int((x1 - x0) / 70), 2), self.tz)
        self._rowinfo = []
        self._glyphs = []
        self._ticks_step = step_s
        paths_visible = [pp for pp in _sort_paths(path for pn in self.panels for path in pn.series)
                         if pp not in self.hidden_paths]
        self._paths_visible = paths_visible
        for i, (panel, rect) in enumerate(zip(self.panels, rows)):
            self._paint_row(p, i, panel, rect, ticks, cols, paths_visible)
        self._paint_markers_lane(p, rows)
        self._paint_axis(p, rows, ticks, step_s)
        p.end()
        self._pm, self._pm_key = pm, key
        self.static_renders += 1
        return pm

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.drawPixmap(0, 0, self._static_layer())
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rows = self._rows()
        clip = ev.rect()
        self._paint_selection(p, rows)
        self._paint_cursors(p, rows)
        self._paint_overlay_values(p, rows)
        p.end()

    # ---- cheap partial repaints of the dynamic layer
    def _dirty_region(self, t: float | None) -> QRegion:
        reg = QRegion()
        if t is None:
            return reg
        x = int(self._x(t))
        rows = self._rows()
        if not rows:
            return reg
        top, bot = int(rows[0].top()) - 6, int(rows[-1].bottom()) + AXIS_H + 2
        reg += QRect(x - 7, top, 14, bot - top)                       # crosshair, dots, cursor flag
        for r in rows:                                                 # header readouts
            reg += QRect(int(r.left() + r.width() * 0.38), int(r.top()), int(r.width() * 0.62) + 1, 18)
        reg += QRect(x - 48, int(rows[-1].bottom()) + 1, 96, AXIS_H)   # time chip
        return reg

    def refresh_dynamic(self, *times: float | None) -> None:
        reg = QRegion()
        for t in times:
            reg += self._dirty_region(t)
        if not reg.isEmpty():
            self.update(reg)

    def _paint_row(self, p: QPainter, i: int, panel: _Panel, rect: QRectF, ticks, cols: int,
                   paths_visible: list[str]) -> None:
        spec = panel.spec
        v0, v1 = self.view
        p.fillRect(rect, _c("plot"))
        p.setPen(QPen(_c("border"), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(rect.adjusted(0.5, 0.5, -0.5, -0.5))
        # data
        decs: dict[str, Decimated] = {}
        vmax = 0.0
        for path in paths_visible:
            s = panel.series.get(path)
            if s is None or not len(s):
                continue
            d = s.decimated(v0, v1, cols)
            decs[path] = d
            if d.vmax is not None:
                vmax = max(vmax, d.vmax)
        if spec.fixed_max:
            top = spec.fixed_max
        else:
            top = max(nice_ceil(vmax * 1.06) if vmax > 0 else spec.floor_max, spec.floor_max)
        self._rowinfo.append((rect, top))
        p.save()
        p.setClipRect(rect.adjusted(1, 1, -1, -1))
        # grid
        gp = QPen(_c("grid"), 1)
        p.setPen(gp)
        for t in ticks:
            x = round(self._x(t)) + 0.5
            p.drawLine(QPointF(x, rect.top() + 1), QPointF(x, rect.bottom() - 1))
        yt = nice_ticks(top, rect.height())
        for v in yt[1:]:
            y = self._y(rect, top, v)
            p.drawLine(QPointF(rect.left(), round(y) + 0.5), QPointF(rect.right(), round(y) + 0.5))
        # marker bands
        self._paint_marker_bands(p, rect)
        # gaps are absence of data: muted rails only (red is reserved for incidents).
        lane_y = rect.bottom() - 3
        failed_col, silent_col = _c("text3", 200), _c("text3", 90)
        for k, path in enumerate(paths_visible):
            d = decs.get(path)
            if d is None:
                continue
            for spans, colr in ((d.failed, failed_col), (d.nodata, silent_col)):
                seen: set[tuple[int, int]] = set()
                for a, b in spans:
                    xa = int(self._x(a))
                    key = (xa, max(int(self._x(b)) - xa, 1))
                    if key not in seen:                      # many gaps per pixel column -> one rail cell
                        seen.add(key)
                        p.fillRect(QRectF(key[0], lane_y - 3 * k, key[1], 2), colr)
        # percentiles
        if self.show_pct:
            self._paint_percentiles(p, panel, rect, top, paths_visible)
        # lines
        for path in paths_visible:
            d = decs.get(path)
            if d is None:
                continue
            col = path_color(path)
            # 1 px pens take Qt's fast stroker (~50x faster than 1.4 px); use the thicker line only when sparse
            pen = QPen(col, 1.4 if d.count <= 600 else 1.0)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            # Small batches of sub-paths per draw call: thousands of separate strokes are slow, but so is
            # one huge multi-subpath stroke (the rasterizer cost grows with the path's bounding area).
            x0, x1 = self._plot_x()
            kx = (x1 - x0) / max(v1 - v0, 1)
            ybase = rect.bottom() - 3
            hmax = rect.height() - 6
            ky = hmax / (top or 1.0)
            is_tp = spec.key == "throughput"
            fill_brush = QColor(col.red(), col.green(), col.blue(), 34)
            lines = QPainterPath()
            fills = QPainterPath()
            nsub = 0
            dots = QPainterPath()
            ndots = 0

            def flush() -> None:
                nonlocal lines, fills, nsub
                if is_tp and not fills.isEmpty():
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(fill_brush)
                    p.drawPath(fills)
                if not lines.isEmpty():
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(pen)
                    p.drawPath(lines)
                lines, fills, nsub = QPainterPath(), QPainterPath(), 0

            for run, band in zip(d.runs, d.bands):
                if band is not None:
                    self._paint_band(p, band, rect, top, cols, col)     # envelope; the M4 line goes on top
                if len(run) == 1:
                    t, v = run[0]
                    dots.addEllipse(QPointF(x0 + (t - v0) * kx, ybase - min(max(v * ky, 0.0), hmax)), 1.8, 1.8)
                    ndots += 1
                    continue
                pts = [QPointF(x0 + (t - v0) * kx, ybase - min(max(v * ky, 0.0), hmax)) for t, v in run]
                lines.moveTo(pts[0])
                for pt in pts[1:]:
                    lines.lineTo(pt)
                if is_tp:
                    fills.moveTo(pts[0].x(), rect.bottom())
                    for pt in pts:
                        fills.lineTo(pt)
                    fills.lineTo(pts[-1].x(), rect.bottom())
                    fills.closeSubpath()
                nsub += 1
                if nsub >= 8 or len(pts) > 400:
                    flush()
            flush()
            if ndots:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(col)
                p.drawPath(dots)
        if not decs or all(d.count == 0 for d in decs.values()):
            p.setPen(_c("text3"))
            p.setFont(self.f_small)
            has_series = any(len(s) for s in panel.series.values())
            msg = self.tr_("nodata")
            if decs:
                msg = self.tr_("gaponly")          # points exist in range but every value is a gap
            elif has_series:
                msg = self.tr_("nosamples")
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, msg)
        p.restore()
        # y labels (gutter)
        p.setFont(self.f_mono)
        p.setPen(_c("text3"))
        fm = QFontMetrics(self.f_mono)
        for v in nice_ticks(top, rect.height()):
            y = self._y(rect, top, v)
            txt = f"{v:g}"
            ty = min(max(y + fm.ascent() / 2 - 1, rect.top() + fm.ascent()), rect.bottom())
            p.drawText(QPointF(rect.left() - 4 - fm.horizontalAdvance(txt), ty), txt)
        self._paint_title(p, panel, rect)

    def _paint_band(self, p: QPainter, band, rect: QRectF, top: float, cols: int, col: QColor) -> None:
        """Dense run: per-pixel-column min/max envelope as one filled step polygon (peaks kept)."""
        x0, x1 = self._plot_x()
        cw = (x1 - x0) / cols
        up: list[QPointF] = []
        lo: list[QPointF] = []
        for b, mn, mx in band:
            xa = x0 + b * cw
            ya = self._y(rect, top, mx)
            yb = max(self._y(rect, top, mn), ya + 1.0)
            up += [QPointF(xa, ya), QPointF(xa + cw, ya)]
            lo += [QPointF(xa + cw, yb), QPointF(xa, yb)]
        lo.reverse()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(col.red(), col.green(), col.blue(), 105))
        p.drawPolygon(QPolygonF(up + lo))

    def _y(self, rect: QRectF, top: float, v: float) -> float:
        h = rect.height() - 6
        return rect.bottom() - 3 - max(0.0, min(v / top if top else 0, 1.0)) * h

    def _tol(self, panel: _Panel) -> float:
        steps = [s.step for s in panel.series.values() if s.step]
        return max(2 * (min(steps) if steps else 0), 3 * self._ms_per_px(), 500)

    def _paint_percentiles(self, p: QPainter, panel: _Panel, rect: QRectF, top: float, paths: list[str]) -> None:
        v0, v1 = self.view
        styles = {50: Qt.PenStyle.DotLine, 95: Qt.PenStyle.DashLine, 99: Qt.PenStyle.DashDotLine}
        p.setFont(self.f_small)
        fm = QFontMetrics(self.f_small)
        used: list[float] = []
        for path in paths:
            s = panel.series.get(path)
            if not s or not len(s):
                continue
            col = path_color(path)
            for pc, val in s.percentiles(v0, v1).items():
                y = self._y(rect, top, val)
                c = QColor(col)
                c.setAlpha(190)
                p.setPen(QPen(c, 1, styles[pc]))
                p.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
                if rect.height() >= 52 and y - 2 > rect.top() + 19 and all(abs(y - u) > 9 for u in used):
                    used.append(y)
                    txt = f"P{pc} {fmt_num(val)}"
                    p.setPen(c)
                    p.drawText(QPointF(rect.right() - 4 - fm.horizontalAdvance(txt), y - 2), txt)

    def _paint_marker_bands(self, p: QPainter, rect: QRectF) -> None:
        for m in self.markers:
            if not self.show_markers.get(m.kind):
                continue
            if m.end_ms is not None and m.kind in ("incident", "maintenance"):
                xa, xb = self._x(m.start_ms), self._x(m.end_ms)
                if xb < rect.left() or xa > rect.right():
                    continue
                if m.kind == "incident":
                    p.fillRect(QRectF(xa, rect.top(), max(xb - xa, 2), rect.height()), _c("crit", 30))
                else:
                    p.fillRect(QRectF(xa, rect.top(), max(xb - xa, 2), rect.height()), _c("warn", 24))
                    p.setPen(QPen(_c("warn", 120), 1, Qt.PenStyle.DashLine))
                    p.drawLine(QPointF(xa, rect.top()), QPointF(xa, rect.bottom()))
            else:
                x = self._x(m.start_ms)
                if x < rect.left() - 1 or x > rect.right() + 1:
                    continue
                p.setPen(QPen(_c(MARKER_COLORS[m.kind], 120), 1, Qt.PenStyle.DotLine))
                p.drawLine(QPointF(round(x) + 0.5, rect.top()), QPointF(round(x) + 0.5, rect.bottom()))

    def _paint_markers_lane(self, p: QPainter, rows: list[QRectF]) -> None:
        if not self._lane_on() or not rows:
            return
        x0, x1 = self._plot_x()
        p.save()
        p.setClipRect(QRectF(x0, 0, x1 - x0, LANE_H))
        for m in self.markers:
            if not self.show_markers.get(m.kind):
                continue
            col = _c(MARKER_COLORS[m.kind])
            if m.kind in ("incident", "maintenance") and m.end_ms is not None:
                xa, xb = self._x(m.start_ms), self._x(m.end_ms)
                y = 1 if m.kind == "incident" else 6
                r = QRectF(xa, y, max(xb - xa, 3), 4)
                p.fillRect(r, col if m.kind == "incident" else _c("warn", 200))
                if m.ongoing:
                    p.fillRect(QRectF(r.right() - 1, y, 1.5, 4), _c("text"))
                self._glyphs.append((r.adjusted(-2, -2, 2, 2), m))
            else:
                x = self._x(m.start_ms)
                cy = LANE_H / 2.0
                if m.kind == "staff":
                    poly = QPolygonF([QPointF(x, cy - 4), QPointF(x + 3.5, cy), QPointF(x, cy + 4), QPointF(x - 3.5, cy)])
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(col)
                    p.drawPolygon(poly)
                else:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(col)
                    p.drawRect(QRectF(x - 2.5, cy - 2.5, 5, 5))
                self._glyphs.append((QRectF(x - 5, 0, 10, LANE_H), m))
        p.restore()

    def _paint_axis(self, p: QPainter, rows: list[QRectF], ticks: list[int], step_s: int) -> None:
        if not rows:
            return
        y = rows[-1].bottom() + 2
        x0, x1 = self._plot_x()
        p.setFont(self.f_mono)
        fm = QFontMetrics(self.f_mono)
        p.setPen(_c("text3"))
        v0, v1 = self.view
        multi_day = (v1 - v0) > 20 * 3600 * 1000
        last_day = None
        for t in ticks:
            x = self._x(t)
            d = local_dt(t, self.tz)
            if step_s >= 86400:
                txt = d.strftime("%d.%m.")
            elif step_s >= 60:
                txt = d.strftime("%H:%M")
            else:
                txt = d.strftime("%H:%M:%S")
            if multi_day and step_s < 86400 and (last_day != d.date() or d.hour == 0 and d.minute == 0):
                txt = d.strftime("%d.%m. %H:%M")
            last_day = d.date()
            w = fm.horizontalAdvance(txt)
            lx = min(max(x - w / 2, x0 - 6), self.width() - w - 2)
            p.drawText(QPointF(lx, y + fm.ascent() + 2), txt)
            p.setPen(QPen(_c("border2"), 1))
            p.drawLine(QPointF(round(x) + 0.5, rows[-1].bottom()), QPointF(round(x) + 0.5, rows[-1].bottom() + 2))
            p.setPen(_c("text3"))

    def _paint_selection(self, p: QPainter, rows: list[QRectF]) -> None:
        sel = self.selection
        if sel is None and not (self._drag and self._drag[0] == "select" and self._drag[3] is not None):
            return
        if self._drag and self._drag[0] == "select" and self._drag[3] is not None:
            sel = self._drag[3]
        a, b = sel
        xa, xb = self._x(a), self._x(b)
        if rows:
            top, bot = rows[0].top(), rows[-1].bottom()
            band = QRectF(xa, top, xb - xa, bot - top)
            p.fillRect(band.intersected(QRectF(self._plot_x()[0], top, self._plot_x()[1] - self._plot_x()[0], bot - top)), _c("sel", 36))
            p.setPen(QPen(_c("sel"), 1))
            for x in (xa, xb):
                if self._plot_x()[0] <= x <= self._plot_x()[1]:
                    p.drawLine(QPointF(round(x) + 0.5, top), QPointF(round(x) + 0.5, bot))
            # duration chip at the bottom of the band
            p.setFont(self.f_small)
            fm = QFontMetrics(self.f_small)
            txt = fmt_duration(b - a)
            w = fm.horizontalAdvance(txt) + 8
            cx = min(max((xa + xb) / 2, self._plot_x()[0] + w / 2), self._plot_x()[1] - w / 2)
            r = QRectF(cx - w / 2, rows[0].top() + 2, w, 14)
            if self.panels:
                p.setPen(QPen(_c("sel"), 1))
                p.setBrush(_c("card", 235))
                p.drawRoundedRect(r, 3, 3)
                p.setPen(_c("text"))
                p.drawText(r, Qt.AlignmentFlag.AlignCenter, txt)

    def _paint_cursors(self, p: QPainter, rows: list[QRectF]) -> None:
        if not rows:
            return
        top, bot = rows[0].top(), rows[-1].bottom()
        v0, v1 = self.view
        if self.cursor_ms is not None and v0 <= self.cursor_ms <= v1:
            x = round(self._x(self.cursor_ms)) + 0.5
            p.setPen(QPen(_c("warn"), 1.2))
            p.drawLine(QPointF(x, top), QPointF(x, bot))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_c("warn"))
            p.drawPolygon(QPolygonF([QPointF(x - 4, top - 0.5), QPointF(x + 4, top - 0.5), QPointF(x, top + 5)]))
        if self.hover_t is not None and v0 <= self.hover_t <= v1:
            x = round(self._x(self.hover_t)) + 0.5
            p.setPen(QPen(_c("text2", 170), 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(x, top), QPointF(x, bot))

    # ---- row header: static title, dynamic readouts
    def _title_text(self, panel: _Panel, rect: QRectF) -> tuple[str, str]:
        title = self.tr_(panel.spec.key)
        if panel.target:
            title += f" · {panel.target}"
        unit = f" ({panel.spec.unit})"
        room = int(max((rect.width() - 10) * 0.42, 60))
        if self.fm_title.horizontalAdvance(title + unit) > room:
            title = self.fm_title.elidedText(title, Qt.TextElideMode.ElideRight,
                                             max(room - self.fm_title.horizontalAdvance(unit), 30))
        return title, unit

    def _paint_title(self, p: QPainter, panel: _Panel, rect: QRectF) -> None:
        title, unit = self._title_text(panel, rect)
        fmt_ = self.fm_title
        p.fillRect(QRectF(rect.left() + 2, rect.top() + 2, fmt_.horizontalAdvance(title + unit) + 8, 14), _c("plot", 215))
        p.setFont(self.f_title)
        p.setPen(_c("text2"))
        y = rect.top() + 2 + fmt_.ascent() - 0.5
        p.drawText(QPointF(rect.left() + 6, y), title)
        p.setPen(_c("text3"))
        p.drawText(QPointF(rect.left() + 6 + fmt_.horizontalAdvance(title), y), unit)

    def _readout(self, panel: _Panel, rect: QRectF, paths: list[str]) -> list[tuple[str, QColor, int]]:
        v0, v1 = self.view
        fm = self.fm_mono
        mode_t = self.hover_t if self.hover_t is not None else self.cursor_ms
        tol = self._tol(panel) if mode_t is not None else 0
        segs: list[tuple[str, QColor, int]] = []
        for path in paths:
            s = panel.series.get(path)
            if not s or not len(s):
                continue
            if mode_t is not None:
                st, v, _ = s.at(mode_t, tol)
                val = fmt_num(v) if st == "value" else (self.tr_("unverified_gap") if st == "gap" else "—")
            elif self.selection is not None:
                sm = s.summary(*self.selection)
                val = f"{self.tr_('avg')} {fmt_num(sm[1])} {self.tr_('max')} {fmt_num(sm[2])}" if sm else "—"
            else:
                last = s.last(v0, v1)
                val = fmt_num(last[0]) if last else "—"
            txt = f"{_abbr(path)} {val}"
            segs.append((txt, path_color(path), fm.horizontalAdvance(txt)))
        sep = 10
        while segs and sum(w for *_, w in segs) + sep * (len(segs) - 1) > (rect.width() - 10) * 0.55:
            segs.pop()
        return segs

    def _paint_overlay_values(self, p: QPainter, rows: list[QRectF]) -> None:
        """Dynamic layer: header readouts, hover dots, time chip. Cost is O(rows * paths * log n)."""
        if not rows or len(self._rowinfo) != len(self.panels):
            return
        v0, v1 = self.view
        t = self.hover_t if self.hover_t is not None else self.cursor_ms
        fm = self.fm_mono
        paths = self._paths_visible
        sep = 10
        for panel, (rect, top) in zip(self.panels, self._rowinfo):
            segs = self._readout(panel, rect, paths)
            if segs:
                val_w = sum(w for *_, w in segs) + sep * (len(segs) - 1)
                x = rect.right() - 4 - val_w
                p.fillRect(QRectF(x - 3, rect.top() + 2, val_w + 6, 14), _c("plot", 230))
                p.setFont(self.f_mono)
                for txt, col, w in segs:
                    p.setPen(col)
                    p.drawText(QPointF(x, rect.top() + 2 + fm.ascent() + 1), txt)
                    x += w + sep
            if t is not None and v0 <= t <= v1:
                tol = self._tol(panel)
                p.save()
                p.setClipRect(rect)
                for path in paths:
                    s = panel.series.get(path)
                    if not s:
                        continue
                    st, v, ts_ = s.at(t, tol)
                    if st == "value":
                        p.setPen(QPen(_c("bg"), 1.5))
                        p.setBrush(path_color(path))
                        p.drawEllipse(QPointF(self._x(ts_), self._y(rect, top, v)), 3, 3)
                p.restore()
        if t is not None and v0 <= t <= v1:
            x0, _x1 = self._plot_x()
            multi_day = (v1 - v0) > 20 * 3600 * 1000
            txt = fmt_clock(t, self.tz, True, multi_day)
            w = fm.horizontalAdvance(txt) + 8
            x = self._x(t)
            y = rows[-1].bottom() + 2
            r = QRectF(min(max(x - w / 2, x0 - 6), self.width() - w - 1), y, w, AXIS_H - 3)
            p.setFont(self.f_mono)
            p.setPen(QPen(_c("border2" if self.hover_t is not None else "warn"), 1))
            p.setBrush(_c("card"))
            p.drawRoundedRect(r, 3, 3)
            p.setPen(_c("text"))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, txt)

    # ---- hit testing
    def _row_at(self, y: float) -> int | None:
        for i, r in enumerate(self._rows()):
            if r.top() - 1 <= y <= r.bottom() + 1:
                return i
        return None

    def _in_plot(self, pos) -> bool:
        x0, x1 = self._plot_x()
        rows = self._rows()
        return bool(rows) and x0 <= pos.x() <= x1 and rows[0].top() - 1 <= pos.y() <= rows[-1].bottom() + 1

    def _near_edge(self, x: float) -> int | None:
        if self.selection is None:
            return None
        for k, t in enumerate(self.selection):
            if abs(self._x(t) - x) <= 4:
                return k
        return None

    def _is_pan_zone(self, pos) -> bool:
        rows = self._rows()
        return bool(rows) and pos.y() > rows[-1].bottom() + 1

    # ---- tooltips
    def _markers_at(self, t: float, slack_ms: float) -> list[Marker]:
        out = []
        for m in self.markers:
            if not self.show_markers.get(m.kind):
                continue
            e = m.end_ms if m.end_ms is not None else m.start_ms
            if m.start_ms - slack_ms <= t <= e + slack_ms:
                out.append(m)
        return out

    def marker_html(self, m: Marker) -> str:
        t = self.tr_(m.kind)
        when = fmt_clock(m.start_ms, self.tz, True, True)
        if m.end_ms is not None and not m.ongoing:
            when += f" – {fmt_clock(m.end_ms, self.tz, True, True)} ({fmt_duration(m.end_ms - m.start_ms)})"
        elif m.ongoing:
            when += f" – {self.tr_('open')}"
        lines = [f"<b>{_esc(t)}</b> {_esc(m.label)}" if m.label else f"<b>{_esc(t)}</b>", _esc(when)]
        if m.detail:
            lines.append(_esc(" · ".join(m.detail)))
        return "<br>".join(lines)

    def hover_html(self, row: int, t: float) -> str:
        panel = self.panels[row]
        spec = panel.spec
        tol = self._tol(panel)
        title = self.tr_(spec.key) + (f" · {panel.target}" if panel.target else "")
        rows = [f"<b>{_esc(title)}</b> · {_esc(fmt_clock(t, self.tz, True, False, True))}"
                f" <span style='color:#79899F'>{_esc(self.tr_('tz'))}</span>"]
        for path in _sort_paths(panel.series):
            if path in self.hidden_paths:
                continue
            s = panel.series[path]
            st, v, ts_ = s.at(t, tol)
            col = path_color(path).name()
            if st == "value":
                body = f"<b>{_esc(fmt_value(v, spec.unit))}</b> <span style='color:#79899F'>@ {_esc(fmt_clock(ts_, self.tz, True, False, True))}</span>"
            elif st == "gap":
                body = _esc(self.tr_("gap_fail" if spec.latency else "gap_none")) + f" <span style='color:#79899F'>@ {_esc(fmt_clock(ts_, self.tz))}</span>"
            else:
                body = f"<span style='color:#79899F'>{_esc(self.tr_('nosamples'))}</span>"
            rows.append(f"<span style='color:{col}'>●</span> {_esc(path)}: {body}")
        for m in self._markers_at(t, self._ms_per_px() * 3)[:4]:
            rows.append(self.marker_html(m))
        return "<br>".join(rows)

    # ---- mouse
    def mouseMoveEvent(self, ev) -> None:
        pos = ev.position()
        gp = ev.globalPosition().toPoint()
        d = self._drag
        if d is not None:
            kind = d[0]
            if kind == "pan":
                dx = pos.x() - d[1]
                self.set_view(d[2] - dx * self._ms_per_px_at(d[3]), d[3] - dx * self._ms_per_px_at(d[3]))
            elif kind == "select":
                a = d[1]
                b = max(self.view[0], min(self._t(pos.x()), self.view[1]))
                self._drag = ("select", a, d[2], (int(min(a, b)), int(max(a, b))) if abs(self._x(a) - pos.x()) >= 2 else None)
                self.hover_t = int(b)
            elif kind == "edge":
                t = int(max(self.full[0], min(self._t(pos.x()), self.full[1])))
                other = self.selection[1 - d[1]]
                self.selection = (min(t, other), max(t, other))
                self.selectionChanged.emit(self.selection)
                self.hover_t = t
            self.update()
            return
        old_t = self.hover_t
        if self._in_plot(pos):
            t = int(max(self.view[0], min(self._t(pos.x()), self.view[1])))
            row = self._row_at(pos.y())
            self.hover_t, self.hover_row = t, row
            if t != old_t:
                self.hovered.emit(t)
            edge = self._near_edge(pos.x())
            self.setCursor(Qt.CursorShape.SizeHorCursor if edge is not None else Qt.CursorShape.CrossCursor)
            if row is not None and (t != old_t or row != self._tip_row):
                self._tip_row = row
                QToolTip.showText(gp, self.hover_html(row, t), self)
        else:
            if self.hover_t is not None:
                self.hover_t = None
                self.hovered.emit(None)
            self.setCursor(Qt.CursorShape.SizeHorCursor if self._is_pan_zone(pos) else Qt.CursorShape.ArrowCursor)
            tip = ""
            for r, m in self._glyphs:
                if r.contains(pos):
                    tip = self.marker_html(m)
                    break
            if tip:
                QToolTip.showText(gp, tip, self)
            else:
                QToolTip.hideText()
        if self.hover_t != old_t:
            self.refresh_dynamic(old_t, self.hover_t, self.cursor_ms)     # only crosshair/readout regions

    def _ms_per_px_at(self, _b: float) -> float:
        return self._ms_per_px()

    def mousePressEvent(self, ev) -> None:
        pos = ev.position()
        self.setFocus()
        btn = ev.button()
        mods = ev.modifiers()
        if btn == Qt.MouseButton.MiddleButton or (btn == Qt.MouseButton.LeftButton and (
                mods & Qt.KeyboardModifier.ShiftModifier or self._is_pan_zone(pos))):
            self._drag = ("pan", pos.x(), self.view[0], self.view[1], None)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if btn == Qt.MouseButton.LeftButton and self._in_plot(pos):
            edge = self._near_edge(pos.x())
            if edge is not None:
                self._drag = ("edge", edge)
                return
            t0 = max(self.view[0], min(self._t(pos.x()), self.view[1]))
            self._drag = ("select", t0, pos.x(), None)
            return
        super().mousePressEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        d = self._drag
        self._drag = None
        if d is None:
            return super().mouseReleaseEvent(ev)
        if d[0] == "select":
            sel = d[3]
            if sel is not None and sel[1] - sel[0] >= 1:
                self.set_selection(sel)
            else:
                self.set_selection(None)       # plain click clears
        elif d[0] == "edge":
            a, b = self.selection
            if b - a < 1:
                self.set_selection(None)
        self.setCursor(Qt.CursorShape.CrossCursor if self._in_plot(ev.position()) else Qt.CursorShape.ArrowCursor)
        self.update()

    def mouseDoubleClickEvent(self, ev) -> None:
        if ev.button() != Qt.MouseButton.LeftButton:
            return
        t = self._t(ev.position().x())
        if self.selection and self.selection[0] <= t <= self.selection[1]:
            self.zoom_to_selection()
        else:
            self.reset_view()

    def wheelEvent(self, ev) -> None:
        mods = ev.modifiers()
        dy = ev.angleDelta().y() or ev.angleDelta().x()
        if mods & Qt.KeyboardModifier.ShiftModifier:
            self.pan(-dy / 120.0 * (self.view[1] - self.view[0]) * 0.1)
            ev.accept()
        elif mods & Qt.KeyboardModifier.ControlModifier or self.wheel_zoom:
            self.zoom(0.8 if dy > 0 else 1.25, self._t(ev.position().x()))
            ev.accept()
        else:
            ev.ignore()

    def leaveEvent(self, _ev) -> None:
        if self.hover_t is not None and self._drag is None:
            old = self.hover_t
            self.hover_t = None
            self.hovered.emit(None)
            self.refresh_dynamic(old, self.cursor_ms)
        QToolTip.hideText()

    def keyPressEvent(self, ev) -> None:
        k = ev.key()
        span = self.view[1] - self.view[0]
        if k == Qt.Key.Key_Left:
            self.pan(-span * 0.2)
        elif k == Qt.Key.Key_Right:
            self.pan(span * 0.2)
        elif k in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom(0.8)
        elif k == Qt.Key.Key_Minus:
            self.zoom(1.25)
        elif k in (Qt.Key.Key_Home, Qt.Key.Key_0):
            self.reset_view()
        elif k == Qt.Key.Key_Escape:
            self.set_selection(None)
        elif k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.zoom_to_selection()
        else:
            return super().keyPressEvent(ev)

    def contextMenuEvent(self, ev) -> None:
        menu = QMenu(self)
        has = self.selection is not None
        acts = [
            (self.tr_("zoomsel"), self.zoom_to_selection, has),
            (self.tr_("setrange"), self.emit_range, has),
            (self.tr_("export"), self.emit_export, True),
            (self.tr_("clear"), lambda: self.set_selection(None), has),
            (self.tr_("reset"), self.reset_view, True),
        ]
        for text, fn, en in acts:
            a = QAction(text, menu)
            a.setEnabled(en)
            a.triggered.connect(lambda _=False, f=fn: f())
            menu.addAction(a)
        menu.exec(ev.globalPos())

    # ---- actions
    def zoom_to_selection(self) -> None:
        if self.selection:
            a, b = self.selection
            self.set_view(a, b)
            self.set_selection(None)

    def effective_range(self) -> tuple[int, int]:
        return self.selection if self.selection else self.view

    def emit_export(self) -> None:
        a, b = self.effective_range()
        self.requestExport.emit(int(a), int(b))

    def emit_range(self) -> None:
        a, b = self.effective_range()
        self.requestRange.emit(int(a), int(b))


def _esc(s: Any) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# --------------------------------------------------------------------------- toolbar widgets
_QSS = """
QPushButton, QToolButton {
  background: #141C28; color: #A4B0C2; border: 1px solid #222D3C; border-radius: 6px;
  padding: 1px 8px; font: 11px 'Segoe UI'; min-height: 20px; }
QPushButton:hover, QToolButton:hover { background: #192331; color: #F2F5FA; border-color: #354156; }
QPushButton:checked, QToolButton:checked { background: #192331; color: #F2F5FA; border-color: #579DFF; }
QPushButton:disabled, QToolButton:disabled { color: #4B586B; border-color: #1A2331; }
QToolButton::menu-indicator { image: none; width: 0; }
QMenu { background: #101620; color: #F2F5FA; border: 1px solid #354156; font: 11px 'Segoe UI'; padding: 3px; }
QMenu::item { padding: 3px 18px 3px 18px; }
QMenu::item:selected { background: #192331; }
QMenu::separator { height: 1px; background: #222D3C; margin: 3px 4px; }
QMenu::indicator { width: 12px; height: 12px; }
QScrollArea { background: transparent; border: none; }
QScrollBar:vertical { background: #0B1018; width: 8px; }
QScrollBar::handle:vertical { background: #354156; border-radius: 4px; min-height: 24px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
"""


class _Chip(QPushButton):
    """Legend entry: colored dot + path name; click toggles visibility."""

    def __init__(self, path: str, parent=None):
        super().__init__(path, parent)
        self.path = path
        self.setCheckable(True)
        self.setChecked(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self.font())
        return QSize(fm.horizontalAdvance(self.path) + 30, 22)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        on = self.isChecked()
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        col = path_color(self.path)
        p.setPen(QPen(col if on else _c("border"), 1))
        p.setBrush(_c("card") if on else _c("bg"))
        p.drawRoundedRect(r, 6, 6)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col if on else _c("text3"))
        p.drawEllipse(QPointF(11, r.center().y()), 3.5, 3.5)
        f = QFont("Segoe UI")
        f.setPixelSize(11)
        f.setStrikeOut(not on)
        p.setFont(f)
        p.setPen(_c("text") if on else _c("text3"))
        p.drawText(QRectF(20, 0, r.width() - 22, r.height() + 1), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.path)
        p.end()


class _Status(QWidget):
    """Single-line elided status text (never grows the layout)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._text = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(18)
        f = QFont("Consolas")
        f.setPixelSize(10)
        self._font = f

    def set_text(self, t: str) -> None:
        if t != self._text:
            self._text = t
            self.update()

    def minimumSizeHint(self) -> QSize:
        return QSize(0, 18)

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setFont(self._font)
        p.setPen(_c("text2"))
        fm = QFontMetrics(self._font)
        p.drawText(self.rect().adjusted(2, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   fm.elidedText(self._text, Qt.TextElideMode.ElideRight, self.width() - 2))
        p.end()


# --------------------------------------------------------------------------- public widget
class ChartPanel(QWidget):
    """Six synchronized panels with hover crosshair, selection, zoom/pan, legend and markers."""

    hovered = Signal(object)            # utc_ms | None while the pointer is over the plot
    selectionChanged = Signal(object)   # (start_ms, end_ms) | None
    viewChanged = Signal(object, object)      # visible window (start_ms, end_ms)

    def __init__(self, action: Callable[[str, dict], None], parent: QWidget | None = None, *,
                 panels: Sequence[str] = PANEL_ORDER, toolbar: bool = True, wheel_zoom: bool = False):
        super().__init__(parent)
        self._action = action
        self.setObjectName("ChartPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(_QSS + "#ChartPanel { background: #0B1018; }")
        self._lang = "en"
        self._view: dict = {}
        self._span = 0
        self._targets: dict[str, list[str]] = {}
        self._target_sig: tuple = ()
        self._chips: dict[str, _Chip] = {}
        self._chip_sig: tuple = ()
        self._toolbar_on = toolbar
        self.canvas = _Canvas(panels)
        self.canvas.wheel_zoom = wheel_zoom
        self.canvas.hovered.connect(self._on_hover)
        self.canvas.selectionChanged.connect(self._on_selection)
        self.canvas.viewChanged.connect(self._on_view)
        self.canvas.requestRange.connect(self._send_range)
        self.canvas.requestExport.connect(self._send_export)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)
        # row 1: legend + options
        self._row1 = QHBoxLayout()
        self._row1.setContentsMargins(0, 0, 0, 0)
        self._row1.setSpacing(4)
        self._legend = QHBoxLayout()
        self._legend.setSpacing(4)
        self._row1.addLayout(self._legend)
        self._row1.addStretch(1)
        self.btn_targets = QToolButton()
        self.btn_targets.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_targets.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_targets.setMenu(QMenu(self.btn_targets))
        self.btn_pct = QPushButton()
        self.btn_pct.setCheckable(True)
        self.btn_pct.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_pct.toggled.connect(self.set_percentiles)
        self.btn_markers = QToolButton()
        self.btn_markers.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_markers.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._marker_menu = QMenu(self.btn_markers)
        self._marker_actions: dict[str, QAction] = {}
        for k in MARKER_KINDS:
            a = QAction(self._marker_menu)
            a.setCheckable(True)
            a.setChecked(True)
            a.toggled.connect(lambda on, kk=k: self.set_marker_visible(kk, on))
            self._marker_menu.addAction(a)
            self._marker_actions[k] = a
        self.btn_markers.setMenu(self._marker_menu)
        for w in (self.btn_targets, self.btn_pct, self.btn_markers):
            self._row1.addWidget(w)
        # row 2: status + buttons
        self._row2 = QHBoxLayout()
        self._row2.setContentsMargins(0, 0, 0, 0)
        self._row2.setSpacing(4)
        self.status = _Status()
        self._row2.addWidget(self.status, 1)
        self.btn_zoomsel = QPushButton()
        self.btn_export = QPushButton()
        self.btn_out = QPushButton("−")
        self.btn_in = QPushButton("+")
        self.btn_reset = QPushButton()
        for b in (self.btn_zoomsel, self.btn_export, self.btn_out, self.btn_in, self.btn_reset):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self._row2.addWidget(b)
        for b in (self.btn_out, self.btn_in):
            b.setFixedWidth(26)
        self.btn_zoomsel.clicked.connect(self.canvas.zoom_to_selection)
        self.btn_export.clicked.connect(self.export_selection)
        self.btn_out.clicked.connect(lambda: self.canvas.zoom(1.25))
        self.btn_in.clicked.connect(lambda: self.canvas.zoom(0.8))
        self.btn_reset.clicked.connect(self.reset_view)
        self._tool_widgets = QWidget()
        tl = QVBoxLayout(self._tool_widgets)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(4)
        tl.addLayout(self._row1)
        tl.addLayout(self._row2)
        root.addWidget(self._tool_widgets)
        self._tool_widgets.setVisible(toolbar)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setWidget(self.canvas)
        root.addWidget(self.scroll, 1)
        self._retranslate()
        self._update_buttons()
        self._update_status()

    # ------------------------------------------------------------------ public API
    def refresh(self, view: dict) -> None:
        """Rebuild from the shared view dict (called about every 2 s while visible)."""
        view = view or {}
        self._view = view
        lang = view.get("language") or (view.get("settings") or {}).get("language")
        if lang in _T and lang != self._lang:
            self._lang = lang
            self._retranslate()
        cv = self.canvas
        cv.lang = self._lang
        before = (cv.full, cv.view, cv.selection)
        changed = False
        series = view.get("series") or {}
        endpoints = view.get("endpoints") or {}
        for panel in cv.panels:
            kind = panel.spec.key
            data = series.get(kind) or {}
            target = panel.target
            if target and target in (endpoints.get(kind) or {}):
                data = endpoints[kind][target]
            elif target:
                panel.target = None          # target vanished: back to aggregate
            fresh: dict[str, _Series] = {}
            for path, pts in data.items():
                if not isinstance(path, str):
                    continue
                if not isinstance(pts, list):
                    pts = list(pts or ())
                prev = panel.series.get(path) if panel.series_target == panel.target else None
                if prev is not None and prev.raw == pts:
                    fresh[path] = prev           # identical input: keep series and its decimation cache
                else:
                    fresh[path] = _Series(path, pts)
                    changed = True
            if set(fresh) != set(panel.series) or panel.series_target != panel.target:
                changed = True
            panel.series, panel.series_target = fresh, panel.target
        # timeline range owned by the parent
        a, b = _int(view.get("start_ms")), _int(view.get("end_ms"))
        if a is None or b is None or b <= a:
            ts = [s.ts[0] for p in cv.panels for s in p.series.values() if len(s)]
            te = [s.ts[-1] for p in cv.panels for s in p.series.values() if len(s)]
            now = _int(view.get("now_ms"))
            if ts and te:
                a, b = min(ts), max(te)
            elif now:
                a, b = now - (_int(view.get("seconds")) or 3600) * 1000, now
            else:
                a, b = cv.full
        old_full = cv.full
        old_span = old_full[1] - old_full[0]
        cv.set_full(a, b)
        span = cv.full[1] - cv.full[0]
        if not self._span or abs(span - old_span) > max(old_span * 0.01, 1500):
            cv.pinned_end = False
            cv.view = cv.full
        elif cv.zoomed():
            w = cv.view[1] - cv.view[0]
            if cv.pinned_end:
                cv.view = (cv.full[1] - w, cv.full[1])
            else:
                s0 = max(cv.full[0], min(cv.view[0], cv.full[1] - w))
                cv.view = (s0, s0 + w)
        else:
            cv.view = cv.full
        self._span = span
        if cv.selection and (cv.selection[1] < cv.full[0] or cv.selection[0] > cv.full[1]):
            cv.selection = None
        markers = collect_markers(view, cv.full[0], cv.full[1])
        if markers != cv.markers:
            cv.markers = markers
            changed = True
        if changed:
            cv.invalidate()
        cv.setMinimumHeight(cv.min_height())
        self._rebuild_legend()
        self._rebuild_targets(endpoints)
        self._update_buttons()
        self._update_status()
        if changed or before != (cv.full, cv.view, cv.selection):
            cv.update()

    def set_cursor(self, utc_ms: int | None) -> None:
        """External cursor (replay position). ``None`` hides it."""
        v = None if utc_ms is None else int(utc_ms)
        if v != self.canvas.cursor_ms:
            old = self.canvas.cursor_ms
            self.canvas.cursor_ms = v
            self._update_status()
            self.canvas.refresh_dynamic(old, v)       # repaint only the old and new cursor regions

    def set_language(self, lang: str) -> None:
        if lang in _T:
            self._lang = lang
            self.canvas.lang = lang
            self._retranslate()
            self.canvas.update()

    def visible_range(self) -> tuple[int, int]:
        return self.canvas.view

    def full_range(self) -> tuple[int, int]:
        return self.canvas.full

    def selection(self) -> tuple[int, int] | None:
        return self.canvas.selection

    def set_selection(self, a: int, b: int) -> None:
        self.canvas.set_selection((a, b))

    def clear_selection(self) -> None:
        self.canvas.set_selection(None)

    def reset_view(self) -> None:
        self.canvas.reset_view()

    def zoom_to(self, a: int, b: int) -> None:
        self.canvas.set_view(a, b)

    def set_percentiles(self, on: bool) -> None:
        self.canvas.show_pct = bool(on)
        if self.btn_pct.isChecked() != bool(on):
            self.btn_pct.setChecked(bool(on))
        self.canvas.update()

    def set_marker_visible(self, kind: str, on: bool) -> None:
        if kind in self.canvas.show_markers:
            self.canvas.show_markers[kind] = bool(on)
            act = self._marker_actions.get(kind)
            if act is not None and act.isChecked() != bool(on):
                act.setChecked(bool(on))
            self.canvas.setMinimumHeight(self.canvas.min_height())
            self.canvas.update()

    def set_path_visible(self, path: str, on: bool) -> None:
        if on:
            self.canvas.hidden_paths.discard(path)
        else:
            self.canvas.hidden_paths.add(path)
        chip = self._chips.get(path)
        if chip is not None and chip.isChecked() != on:
            chip.blockSignals(True)
            chip.setChecked(on)
            chip.blockSignals(False)
        self.canvas.update()

    def hidden_paths(self) -> set[str]:
        return set(self.canvas.hidden_paths)

    def set_target(self, kind: str, target: str | None) -> None:
        """Show one endpoint of ``kind`` (needs view['endpoints']); None = aggregate."""
        for panel in self.canvas.panels:
            if panel.spec.key == kind:
                panel.target = target
        if self._view:
            self.refresh(self._view)

    def targets(self) -> dict[str, list[str]]:
        return {k: list(v) for k, v in self._targets.items()}

    def export_selection(self) -> None:
        self.canvas.emit_export()

    def apply_selection_to_timeline(self) -> None:
        self.canvas.emit_range()

    # ------------------------------------------------------------------ internals
    def _send_export(self, a: int, b: int) -> None:
        self._action("export", {"start_ms": int(a), "end_ms": int(b)})

    def _send_range(self, a: int, b: int) -> None:
        self._action("range", {"start_ms": int(a), "end_ms": int(b), "seconds": max(int(round((b - a) / 1000)), 1)})

    def _on_hover(self, t) -> None:
        self._update_status()
        self.hovered.emit(t)

    def _on_selection(self, sel) -> None:
        self._update_buttons()
        self._update_status()
        self.selectionChanged.emit(sel)

    def _on_view(self, a: int, b: int) -> None:
        self._update_buttons()
        self._update_status()
        self.viewChanged.emit(a, b)

    def _retranslate(self) -> None:
        t = self.canvas.tr_ if False else (lambda k: _T[self._lang].get(k) or _T["en"][k])
        self.canvas.lang = self._lang
        self.btn_pct.setText(t("pct"))
        self.btn_pct.setToolTip(t("pct_tip"))
        self.btn_markers.setText(t("markers") + " ▾")
        self.btn_targets.setText(t("targets") + " ▾")
        self.btn_zoomsel.setText(t("zoomsel"))
        self.btn_zoomsel.setToolTip(t("zoom_tip"))
        self.btn_export.setText(t("export"))
        self.btn_export.setToolTip(t("export_tip"))
        self.btn_out.setToolTip(t("zout"))
        self.btn_in.setToolTip(t("zin"))
        self.btn_reset.setText(t("reset"))
        self.btn_reset.setToolTip(t("reset_tip"))
        self.canvas.setToolTip("")
        for k, a in self._marker_actions.items():
            a.setText(t(k))
        for c in self._chips.values():
            c.setToolTip(t("legend_tip"))
        self._chip_sig = ()
        self._target_sig = ()
        self._update_status()

    def _rebuild_legend(self) -> None:
        paths = _sort_paths(path for pn in self.canvas.panels for path in pn.series)
        sig = tuple(paths)
        if sig == self._chip_sig:
            return
        self._chip_sig = sig
        for c in self._chips.values():
            self._legend.removeWidget(c)
            c.deleteLater()
        self._chips = {}
        for path in paths:
            c = _Chip(path)
            c.setChecked(path not in self.canvas.hidden_paths)
            c.setToolTip(_T[self._lang]["legend_tip"])
            c.clicked.connect(lambda _=False, pp=path: self._chip_clicked(pp))
            self._legend.addWidget(c)
            self._chips[path] = c

    def _chip_clicked(self, path: str) -> None:
        from PySide6.QtWidgets import QApplication
        ctrl = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier)
        if ctrl:
            for p in self._chips:
                self.set_path_visible(p, p == path)
        else:
            self.set_path_visible(path, path in self.canvas.hidden_paths)

    def _rebuild_targets(self, endpoints: dict) -> None:
        kinds = {p.spec.key for p in self.canvas.panels}
        tg: dict[str, list[str]] = {}
        for kind in PANEL_ORDER:
            if kind in kinds and isinstance(endpoints.get(kind), dict) and endpoints[kind]:
                tg[kind] = sorted(str(t) for t in endpoints[kind])
        self._targets = tg
        cur = tuple((p.spec.key, p.target) for p in self.canvas.panels)
        sig = (tuple((k, tuple(v)) for k, v in tg.items()), cur, self._lang)
        self.btn_targets.setVisible(bool(tg))
        if sig == self._target_sig:
            return
        self._target_sig = sig
        menu = self.btn_targets.menu()
        menu.clear()
        t = _T[self._lang]
        n_sel = 0
        for kind, names in tg.items():
            panel = next(p for p in self.canvas.panels if p.spec.key == kind)
            hdr = menu.addAction(t[kind])
            hdr.setEnabled(False)
            for label, value in [(t["aggregate"], None)] + [(n, n) for n in names]:
                a = QAction(label, menu)
                a.setCheckable(True)
                a.setChecked(panel.target == value)
                a.triggered.connect(lambda _=False, k=kind, v=value: self.set_target(k, v))
                menu.addAction(a)
            if panel.target:
                n_sel += 1
            menu.addSeparator()
        self.btn_targets.setText(t["targets"] + (f" ({n_sel})" if n_sel else "") + " ▾")

    def _update_buttons(self) -> None:
        has = self.canvas.selection is not None
        self.btn_zoomsel.setVisible(has)
        self.btn_export.setEnabled(bool(self.canvas.full[1] > self.canvas.full[0]))
        self.btn_reset.setEnabled(has or self.canvas.zoomed())
        span_ok = (self.canvas.full[1] - self.canvas.full[0]) > MIN_SPAN_MS
        self.btn_in.setEnabled(span_ok and (self.canvas.view[1] - self.canvas.view[0]) > MIN_SPAN_MS)
        self.btn_out.setEnabled(self.canvas.zoomed())

    def _update_status(self) -> None:
        cv = self.canvas
        t = _T[self._lang]
        a, b = cv.view
        multi = (b - a) > 20 * 3600 * 1000
        parts = []
        if cv.hover_t is not None:
            parts.append(fmt_clock(cv.hover_t, cv.tz, True, True, True))
        elif cv.cursor_ms is not None:
            parts.append(f"{t['replay']} {fmt_clock(cv.cursor_ms, cv.tz, True, True)}")
        if cv.selection:
            s0, s1 = cv.selection
            parts.append(f"{t['selection']} {fmt_clock(s0, cv.tz, True, multi)} → {fmt_clock(s1, cv.tz, True, multi)} ({fmt_duration(s1 - s0)})")
        parts.append(f"{fmt_clock(a, cv.tz, True, True)} → {fmt_clock(b, cv.tz, True, True)} ({fmt_duration(b - a)}"
                     + (f", {t['zoomed'].lower()}" if cv.zoomed() else "") + ")")
        parts.append(t["tz"])
        self.status.set_text(" · ".join(parts))
        self.status.setToolTip(t["range_tip"])
