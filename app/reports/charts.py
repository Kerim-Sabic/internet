"""Deterministic vector chart primitives shared by the PDF and HTML renderers.

A chart is a (width, height, prims) tuple in points with a top-left origin. Primitives:
  ("rect", x, y, w, h, fill, stroke|None)
  ("line", x1, y1, x2, y2, color, width)
  ("poly", [(x, y), ...], color, width)          open polyline
  ("text", x, y, text, size, color, anchor, bold)  y is the baseline; anchor start|middle|end
  ("tri", x, y, size, color)                      downward marker centred on x, tip at y
Only measured values are drawn; None leaves a gap.
"""
from __future__ import annotations

import datetime as dt

from .collect import HOUR, MINUTE, PATHS, Scan
from .text import ZONE, Text

INK = "#141C28"
MUTED = "#5B6678"
FAINT = "#8A95A6"
RULE = "#D5DCE6"
GRID = "#E7ECF2"
PAPER_ALT = "#F3F6FA"
ETH = "#579DFF"
WIFI = "#A78BFA"
NET = "#4CC9D9"
OK = "#36D399"
OK_SOFT = "#A6EBCB"
WARN = "#F5B84B"
CRIT = "#FF626B"
NODATA = "#DCE1E8"
PATH_COLOR = {"Ethernet": ETH, "Wi-Fi": WIFI}


def _ticks(t: Text, start: int, end: int) -> list[tuple[int, str]]:
    span = end - start
    if span <= 14 * HOUR:
        step_h, fmt = (1 if span <= 6 * HOUR else 2), "hour"
    elif span <= 40 * HOUR:
        step_h, fmt = 3, "hour"
    elif span <= 4 * 24 * HOUR:
        step_h, fmt = 12, "dayhour"
    else:
        days = span / (24 * HOUR)
        step_h, fmt = 24 * (1 if days <= 10 else 2 if days <= 20 else 4 if days <= 40 else 14), "day"
    out = []
    if fmt == "day":
        step = step_h // 24
        day = dt.datetime.fromtimestamp(start / 1000, ZONE).date()
        while True:
            ms = int(dt.datetime.combine(day, dt.time(), ZONE).timestamp() * 1000)
            if ms > end:
                break
            if ms >= start and day.toordinal() % step == 0:
                label = f"{t.weekday(ms)} {day.strftime('%d.%m.')}" if t.lang == "bs"                     else f"{t.weekday(ms)} {day.strftime('%m-%d')}"
                out.append((ms, label))
            day += dt.timedelta(days=1)
        return out
    cur = dt.datetime.fromtimestamp(start / 1000, dt.timezone.utc).replace(minute=0, second=0,
                                                                           microsecond=0)
    while True:
        ms = int(cur.timestamp() * 1000)
        if ms > end:
            break
        local = cur.astimezone(ZONE)
        if ms >= start and local.hour % step_h == 0:
            label = local.strftime("%H:%M") if fmt == "hour" else                 f"{t.weekday(ms)} {local.strftime('%H:%M')}"
            out.append((ms, label))
        cur += dt.timedelta(hours=1)
    return out


def _anchor(x: float, lo: float, hi: float) -> str:
    """Keep edge tick labels inside the drawing."""
    return "start" if x - lo < 14 else "end" if hi - x < 14 else "middle"


def _legend(prims, x, y, items, size=7.5):
    for color, label in items:
        prims.append(("rect", x, y - 7, 9, 7, color, None))
        prims.append(("text", x + 12, y - 0.8, label, size, MUTED, "start", False))
        x += 18 + len(label) * size * 0.5
    return x


def strip(t: Text, sc: Scan, width: float, start_ms: int | None = None, end_ms: int | None = None,
          markers: list[int] | None = None, paths=PATHS) -> tuple[float, float, list]:
    """Availability strip per path: down if any confirmed failure in the column."""
    start = start_ms if start_ms is not None else sc.start_ms
    end = end_ms if end_ms is not None else sc.end_ms
    label_w, row_h, gap = 92, 15, 7
    bx, bw = label_w, width - label_w - 4
    top = 12 if markers else 4
    prims: list = []
    cols = max(1, min(int(bw * 1.5), max(1, (end - start) // MINUTE)))
    span = end - start
    for r, path in enumerate(paths):
        y = top + r * (row_h + gap)
        prims.append(("text", 0, y + row_h - 4, t.path(path), 8, INK, "start", True))
        prims.append(("rect", bx, y, bw, row_h, NODATA, None))
        bits = sc.bits.get((path, "internet"))
        obs = sc.observed.get(path)
        runs: list[list] = []
        for c in range(cols):
            a = start + span * c // cols
            b = start + span * (c + 1) // cols
            i0 = max(0, sc.index(a))
            i1 = min(sc.minutes, max(i0 + 1, sc.index(b - 1) + 1))
            if bits is None:
                st = NODATA
            else:
                seg = bits[i0:i1]
                if any(v & 2 for v in seg):
                    st = CRIT
                else:
                    seen = sum(obs[i0:i1]) if obs is not None else 0
                    frac = seen / (60.0 * max(1, i1 - i0))
                    st = NODATA if frac <= 0 else OK_SOFT if frac < 0.9 else OK
            if runs and runs[-1][2] == st:
                runs[-1][1] = c + 1
            else:
                runs.append([c, c + 1, st])
        for c0, c1, st in runs:
            if st == NODATA:
                continue
            x0 = bx + bw * c0 / cols
            x1 = bx + bw * c1 / cols
            w = max(0.6, x1 - x0) if st == CRIT else x1 - x0
            prims.append(("rect", x0, y, w, row_h, st, None))
    axis_y = top + len(paths) * (row_h + gap) - gap + 3
    prims.append(("line", bx, axis_y, bx + bw, axis_y, RULE, 0.6))
    for ms, label in _ticks(t, start, end):
        x = bx + bw * (ms - start) / span
        prims.append(("line", x, axis_y, x, axis_y + 3, FAINT, 0.6))
        prims.append(("text", x, axis_y + 11, label, 6.8, MUTED, _anchor(x, bx, bx + bw), False))
    for ms in markers or ():
        if start <= ms <= end:
            x = bx + bw * (ms - start) / span
            prims.append(("tri", x, top - 1.5, 6, WARN))
    ly = axis_y + 25
    _legend(prims, bx, ly, [(OK, t("legend.up")), (CRIT, t("legend.down")),
                            (OK_SOFT, t("legend.partial")), (NODATA, t("legend.nodata"))])
    return width, ly + 4, prims


def _nice(v: float) -> float:
    if v <= 0:
        return 1.0
    import math
    e = 10 ** math.floor(math.log10(v))
    for m in (1, 2, 2.5, 5, 10):
        if v <= m * e:
            return m * e
    return 10 * e


def bars(t: Text, buckets: list[tuple[str, dict[str, float | None], dict[str, float | None]]],
         width: float, unit: str = "min", height: float = 120) -> tuple[float, float, list]:
    """Grouped bars: buckets = [(label, {path: value}, {path: coverage_pct})]."""
    prims: list = []
    left, bottom, top = 34, 22, 8
    pw, ph = width - left - 4, height - bottom - top
    vmax = _nice(max([v for _, vals, _ in buckets for v in vals.values() if v is not None] + [0.0]))
    for k in range(3):
        val = vmax * k / 2
        y = top + ph - ph * k / 2
        prims.append(("line", left, y, left + pw, y, GRID if k else RULE, 0.6))
        prims.append(("text", left - 4, y + 2.5, f"{t.num(val, 0 if val >= 10 or val == 0 else 1)}",
                      6.8, MUTED, "end", False))
    prims.append(("text", 0, top - 1, unit, 6.8, MUTED, "start", False))
    n = max(1, len(buckets))
    slot = pw / n
    bw = max(1.0, min(14.0, slot * 0.36))
    every = max(1, int(n / max(1, pw / 34)))
    for i, (label, vals, cov) in enumerate(buckets):
        cx = left + slot * (i + 0.5)
        for j, path in enumerate(PATHS):
            x = cx - bw + j * bw
            c = cov.get(path)
            if c is None or c < 50:
                prims.append(("rect", x + 0.3, top, bw - 0.6, ph, PAPER_ALT, None))
            v = vals.get(path)
            if v:
                h = max(0.8, ph * v / vmax)
                prims.append(("rect", x + 0.3, top + ph - h, bw - 0.6, h, PATH_COLOR[path], None))
        if i % every == 0:
            prims.append(("text", cx, top + ph + 10, label, 6.6, MUTED, "middle", False))
    ly = height + 6
    _legend(prims, left, ly, [(ETH, t.path("Ethernet")), (WIFI, t.path("Wi-Fi")),
                              (PAPER_ALT, t("legend.nodata"))])
    return width, ly + 4, prims


def lines(t: Text, series: list[tuple[str, str, list[tuple[int, float | None]]]], start: int,
          end: int, width: float, unit: str = "ms", height: float = 120) -> tuple[float, float, list]:
    prims: list = []
    left, bottom, top = 34, 22, 8
    pw, ph = width - left - 4, height - bottom - top
    vals = [v for _, _, pts in series for _, v in pts if v is not None]
    vmax = _nice(max(vals + [0.0]) * 1.08)
    for k in range(3):
        val = vmax * k / 2
        y = top + ph - ph * k / 2
        prims.append(("line", left, y, left + pw, y, GRID if k else RULE, 0.6))
        prims.append(("text", left - 4, y + 2.5, t.num(val, 0), 6.8, MUTED, "end", False))
    prims.append(("text", 0, top - 1, unit, 6.8, MUTED, "start", False))
    span = max(1, end - start)
    for _, color, pts in series:
        cur: list = []
        for ms, v in pts:
            if v is None:
                if len(cur) > 1:
                    prims.append(("poly", cur, color, 1.1))
                elif len(cur) == 1:
                    prims.append(("rect", cur[0][0] - 0.8, cur[0][1] - 0.8, 1.6, 1.6, color, None))
                cur = []
                continue
            cur.append((left + pw * (ms - start) / span, top + ph - ph * min(v, vmax) / vmax))
        if len(cur) > 1:
            prims.append(("poly", cur, color, 1.1))
        elif len(cur) == 1:
            prims.append(("rect", cur[0][0] - 0.8, cur[0][1] - 0.8, 1.6, 1.6, color, None))
    for ms, label in _ticks(t, start, end):
        x = left + pw * (ms - start) / span
        prims.append(("line", x, top + ph, x, top + ph + 3, FAINT, 0.6))
        prims.append(("text", x, top + ph + 11, label, 6.6, MUTED, _anchor(x, left, left + pw), False))
    _legend(prims, left, height + 6, [(c, label) for label, c, _ in series])
    return width, height + 10, prims


def heat(t: Text, rows: list[tuple[str, list[float | None]]], width: float) -> tuple[float, float, list]:
    """rows of 24 hourly downtime minutes (None = not measured)."""
    prims: list = []
    left, cell_h, gap = 54, 12, 2
    cw = (width - left - 4) / 24
    for h in range(0, 24, 3):
        prims.append(("text", left + cw * (h + 0.5), 8, f"{h:02d}", 6.6, MUTED, "middle", False))
    for r, (label, vals) in enumerate(rows):
        y = 12 + r * (cell_h + gap)
        prims.append(("text", 0, y + cell_h - 3, label, 7.2, INK, "start", False))
        for h, v in enumerate(vals[:24]):
            x = left + h * cw
            if v is None:
                color = NODATA
            elif v <= 0:
                color = "#E3F7EE"
            elif v < 2:
                color = "#FFD3D5"
            elif v < 10:
                color = "#FF9DA2"
            else:
                color = CRIT
            prims.append(("rect", x + 0.6, y, cw - 1.2, cell_h, color, None))
    ly = 12 + len(rows) * (cell_h + gap) + 12
    _legend(prims, left, ly, [("#E3F7EE", "0"), ("#FFD3D5", "<2 min"), ("#FF9DA2", "2–10 min"),
                              (CRIT, "≥10 min"), (NODATA, t("legend.nodata"))])
    return width, ly + 4, prims
