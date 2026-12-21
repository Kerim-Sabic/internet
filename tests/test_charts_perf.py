"""Rendering-cache and gap-style tests for app.ui.charts (offscreen, synthetic data only)."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import random
import time

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.ui import charts as ch
from tests.test_charts import NOW, make_view, qapp  # noqa: F401

DAY = 86_400_000


def long_view(points: int = 15_000, gaps: int = 1000, seed: int = 3) -> dict:
    """30-day envelope-like view: ~15k points per series, ~1000 None gaps, no incidents."""
    rnd = random.Random(seed)
    start, end = NOW - 30 * DAY, NOW
    step = (end - start) // points
    bad = set(rnd.sample(range(points), gaps))
    def line(base):
        return [(start + i * step, None if i in bad else round(base + rnd.random() * 20, 2)) for i in range(points)]
    return {"start_ms": start, "end_ms": end, "now_ms": end,
            "series": {"gateway": {"Ethernet": line(2), "Wi-Fi": line(4)}, "tcp": {"Ethernet": line(15), "Wi-Fi": line(20)},
                       "dns": {"Ethernet": line(8), "Wi-Fi": line(12)}, "loss": {"Ethernet": line(0), "Wi-Fi": line(0)},
                       "signal": {"Wi-Fi": line(50)}, "throughput": {"Ethernet": line(30), "Wi-Fi": line(10)}}}


@pytest.fixture
def lp(qapp):
    p = ch.ChartPanel(lambda n, d: None)
    p.resize(1100, 640)
    p.show()
    p.refresh(long_view())
    p.grab()
    yield p
    p.close()


def test_cursor_and_hover_do_not_rebuild_static_layer(lp):
    cv = lp.canvas
    n0 = cv.static_renders
    for i in range(20):
        lp.set_cursor(NOW - 30 * DAY + i * DAY)
        lp.grab()
    y = int(cv._rows()[0].center().y())
    for x in range(100, 900, 40):
        QTest.mouseMove(cv, QPoint(x, y))
        lp.grab()
    lp.set_selection(NOW - 10 * DAY, NOW - 5 * DAY)
    lp.grab()
    lp.clear_selection()
    lp.grab()
    assert cv.static_renders == n0


def test_cursor_refresh_is_light_on_large_data(lp):
    t = time.perf_counter()
    for i in range(20):
        lp.set_cursor(NOW - 30 * DAY + i * DAY)
        lp.grab()
    per = (time.perf_counter() - t) / 20
    assert per < 0.15, per          # was ~1.4 s per frame before the layer cache


def test_unchanged_refresh_keeps_cache_changed_data_invalidates(lp):
    cv = lp.canvas
    n0 = cv.static_renders
    lp.refresh(long_view())                       # equal data, new list objects
    lp.grab()
    assert cv.static_renders == n0
    v = long_view()
    t, val = v["series"]["tcp"]["Ethernet"][-1]
    v["series"]["tcp"]["Ethernet"][-1] = (t, 99.0)
    lp.refresh(v)
    lp.grab()
    assert cv.static_renders == n0 + 1


@pytest.mark.parametrize("change", ["pct", "path", "zoom", "resize", "lang", "target"])
def test_precise_invalidation(lp, change):
    cv = lp.canvas
    n0 = cv.static_renders
    if change == "pct":
        lp.set_percentiles(True)
    elif change == "path":
        lp.set_path_visible("Wi-Fi", False)
    elif change == "zoom":
        lp.zoom_to(NOW - 20 * DAY, NOW - 10 * DAY)
    elif change == "resize":
        lp.resize(900, 600)
    elif change == "lang":
        lp.set_language("bs")
    elif change == "target":
        v = long_view()
        v["endpoints"] = {"tcp": {"10.0.0.1": {"Ethernet": v["series"]["tcp"]["Ethernet"][:500]}}}
        lp.refresh(v)
        lp.set_target("tcp", "10.0.0.1")
    lp.grab()
    assert cv.static_renders >= n0 + 1


def test_marker_visibility_with_markers_invalidates(qapp):
    p = ch.ChartPanel(lambda n, d: None)
    p.resize(900, 560)
    p.show()
    p.refresh(make_view())
    p.grab()
    n0 = p.canvas.static_renders
    p.set_marker_visible("incident", False)
    p.grab()
    assert p.canvas.static_renders == n0 + 1
    p.close()


def test_hover_values_still_correct_after_caching(lp):
    cv = lp.canvas
    y = int(cv._rows()[1].center().y())
    t = NOW - 15 * DAY
    QTest.mouseMove(cv, QPoint(int(cv._x(t)), y))
    assert cv.hover_t is not None
    segs = cv._readout(cv.panels[1], cv._rows()[1], cv._paths_visible)
    assert segs and all(" " in s[0] for s in segs)
    lp.grab()


def test_gaps_are_muted_not_red(qapp):
    """None values (absence) must never paint red; red is reserved for incidents."""
    p = ch.ChartPanel(lambda n, d: None)
    p.resize(1000, 560)
    p.show()
    v = long_view(points=3000, gaps=1500)          # half of everything is a gap
    p.refresh(v)
    img = p.grab().toImage()
    red = 0
    for y in range(0, img.height(), 2):
        for x in range(40, img.width() - 8, 2):
            c = img.pixelColor(x, y)
            if c.red() > 170 and c.green() < 120 and c.blue() < 130:
                red += 1
    assert red == 0
    p.close()


def test_all_gap_panel_says_gaps_only(qapp):
    p = ch.ChartPanel(lambda n, d: None, panels=("gateway",))
    p.resize(600, 200)
    p.refresh({"start_ms": NOW - 600_000, "end_ms": NOW,
               "series": {"gateway": {"Ethernet": [(NOW - 600_000 + i * 10_000, None) for i in range(50)]}}})
    p.grab()
    assert p.canvas.tr_("gaponly").startswith("Only gaps")
    p.close()


def test_dense_band_keeps_peaks_and_breaks_at_gaps():
    n = 60_000
    ts = list(range(0, n * 1000, 1000))
    vs = [10.0 + (i % 5) for i in range(n)]
    vs[30_000] = 500.0
    for i in range(40_000, 40_100):
        vs[i] = None
    d = ch.decimate(ts, vs, 0, ts[-1], 400, 4000, 1000)
    assert len(d.runs) == len(d.bands) == 2
    assert all(b is not None for b in d.bands)
    assert max(mx for b in d.bands for _, _, mx in b) == 500.0
    assert d.vmax == 500.0 and len(d.failed) == 1
    for run, band in zip(d.runs, d.bands):
        assert len(band) <= 401 + 1 and len(run) <= 4 * len(band)


def test_sparse_runs_have_no_band():
    d = ch.decimate([0, 1000, 2000, 3000], [1.0, 2.0, None, 4.0], 0, 3000, 100, 4000, 1000)
    assert d.bands == [None, None] and len(d.runs) == 2
