"""Offline tests for app.ui.charts (offscreen Qt, synthetic data only inside this file)."""
from __future__ import annotations

import math
import os
import random

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.ui import charts as ch

NOW = 1_797_854_400_000          # arbitrary fixed instant (UTC ms)
HOUR = 3_600_000


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    for f in ("segoeui.ttf", "segoeuib.ttf", "consola.ttf"):   # offscreen has no system fonts
        p = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", f)
        if os.path.exists(p):
            QFontDatabase.addApplicationFont(p)
    return app


def make_view(seconds: int = 3600, step_s: int = 1, seed: int = 7, wifi: bool = True) -> dict:
    """Deterministic synthetic view: outage (None block), silent hole, spike, markers."""
    rnd = random.Random(seed)
    end = NOW
    start = end - seconds * 1000
    ts = list(range(start, end, step_s * 1000))
    n = len(ts)
    o0, o1 = int(n * 0.55), int(n * 0.55) + max(int(120 / step_s), 3)       # failures (None)
    h0, h1 = int(n * 0.30), int(n * 0.30) + max(int(90 / step_s), 3)         # no samples at all

    def series(base, jitter, spike_at=None, spike=0.0, fail=True, hole=True):
        out = []
        for i, t in enumerate(ts):
            if hole and h0 <= i < h1:
                continue
            if fail and o0 <= i < o1:
                out.append((t, None))
                continue
            v = base + rnd.random() * jitter
            if spike_at is not None and i == spike_at:
                v = spike
            out.append((t, round(v, 2)))
        return out

    series_d = {
        "gateway": {"Ethernet": series(1.2, 1.5, int(n * 0.7), 85.0, fail=False),
                    "Wi-Fi": series(3.0, 6.0, None, 0, fail=False)},
        "tcp": {"Ethernet": series(14.0, 6.0, int(n * 0.2), 210.0),
                "Wi-Fi": series(22.0, 15.0)},
        "dns": {"Ethernet": series(9.0, 5.0), "Wi-Fi": series(15.0, 12.0)},
        "loss": {"Ethernet": [(t, 0.0) for t in ts], "Wi-Fi": [(t, 0.0 if (i // 90) % 7 else 2.5) for i, t in enumerate(ts)]},
        "signal": {"Wi-Fi": [(t, 70 + 10 * math.sin(i / 300)) for i, t in enumerate(ts)]} if wifi else {},
        "throughput": {"Ethernet": [(t, 40 + 30 * math.sin(i / 200) ** 2) for i, t in enumerate(ts)],
                       "Wi-Fi": [(t, 12 + 8 * math.sin(i / 150) ** 2) for i, t in enumerate(ts)]},
    }
    return {
        "now_ms": end, "start_ms": start, "end_ms": end, "seconds": seconds,
        "series": series_d,
        "incidents": [{"id": "inc-1", "title": "Internet unreachable", "domain": "internet",
                       "status": "resolved", "confidence": "high", "start_ms": ts[o0], "end_ms": ts[o1], "paths": ["Ethernet"]},
                      {"id": "inc-2", "title": "Wi-Fi roaming", "domain": "wifi", "status": "open",
                       "confidence": "medium", "start_ms": ts[int(n * 0.85)], "end_ms": None, "paths": ["Wi-Fi"]}],
        "staff": [{"id": "s1", "kind": "staff", "ts_ms": ts[int(n * 0.45)], "data": {"note": "Staff reported slow card terminal", "who": "Floor"}}],
        "changes": [{"id": "c1", "kind": "change", "ts_ms": ts[int(n * 0.10)], "data": {"type": "maintenance", "title": "Router firmware update",
                                                                                         "duration_ms": 8 * 60_000}},
                    {"id": "c2", "kind": "change", "ts_ms": ts[int(n * 0.75)], "data": {"title": "Access point moved"}}],
        "endpoints": {"tcp": {"1.1.1.1": {"Ethernet": series(12.0, 4.0)}, "9.9.9.9": {"Ethernet": series(18.0, 8.0)}},
                      "dns": {"8.8.8.8": {"Ethernet": series(8.0, 3.0)}}},
    }


@pytest.fixture
def panel(qapp):
    actions: list = []
    p = ch.ChartPanel(lambda n, d: actions.append((n, d)))
    p.resize(1000, 560)
    p.show()
    p.refresh(make_view())
    p.actions = actions
    yield p
    p.close()


# ---------------------------------------------------------------- pure helpers
def test_normalize_points_cleans_without_inventing():
    pts = [(3000, 3.0), (1000, 1.0), (2000, None), (2000, float("nan")), ("x", 1), (4000, True), (5000, float("inf")), (1000, 9.0), (6000,)]
    ts, vs = ch.normalize_points(pts)
    assert ts == [1000, 2000, 3000, 4000, 5000, 6000]
    assert vs == [9.0, None, 3.0, None, None, None]       # nan/inf/bool/missing -> gap, duplicate keeps last
    assert ch.normalize_points(None) == ([], [])


def test_decimate_keeps_spike_and_bounds_points():
    n = 200_000
    ts = list(range(0, n * 1000, 1000))
    vs = [10.0 + (i % 7) * 0.1 for i in range(n)]
    vs[123_456] = 987.0            # one-sample spike
    vs[77_777] = 0.001             # one-sample dip
    d = ch.decimate(ts, vs, ts[0], ts[-1], 500, 4000, 1000)
    pts = [p for r in d.runs for p in r]
    assert len(pts) <= 500 * 4 + 8
    assert d.vmax == 987.0 and d.vmin == 0.001
    assert (ts[123_456], 987.0) in pts and (ts[77_777], 0.001) in pts
    assert [t for t, _ in pts] == sorted(t for t, _ in pts)
    assert not d.failed and not d.nodata


def test_decimate_preserves_failure_and_silence_boundaries():
    ts = list(range(0, 600_000, 1000))
    vs = [5.0] * 600
    for i in range(200, 230):
        vs[i] = None                              # 30 s of failed probes
    keep = [i for i in range(600) if not 400 <= i < 450]   # 50 s with no samples at all
    ts2 = [ts[i] for i in keep]
    vs2 = [vs[i] for i in keep]
    d = ch.decimate(ts2, vs2, 0, 600_000, 100, 4000, 1000)
    assert d.failed == [(200_000, 230_000)] or d.failed == [(200_000, 201_000 + 28_000 + 1_000)] or d.failed[0][0] == 200_000
    assert len(d.failed) == 1 and d.failed[0][0] == 200_000 and d.failed[0][1] <= 230_000
    assert d.nodata == [(399_000, 450_000)]
    assert len(d.runs) == 3                        # split at the failure and at the silent hole
    for run in d.runs:                             # no line may be drawn across a gap
        for (t1, _), (t2, _) in zip(run, run[1:]):
            assert not (200_000 <= t1 < 230_000 or t2 - t1 > 4000)
    assert all(v is not None for r in d.runs for _, v in r)


def test_decimate_all_none_and_empty():
    d = ch.decimate([0, 1000, 2000], [None, None, None], 0, 2000, 10, 4000, 1000)
    assert d.runs == [] and d.vmax is None and d.failed == [(0, 3000)]
    assert ch.decimate([], [], 0, 10, 10, 10).runs == []


def test_percentile_nearest_rank():
    vals = sorted(range(1, 101))
    assert ch.percentile(vals, 50) == 50 and ch.percentile(vals, 95) == 95 and ch.percentile(vals, 99) == 99
    assert ch.percentile([], 50) is None and ch.percentile([7.0], 99) == 7.0


def test_series_percentiles_ignore_gaps():
    s = ch._Series("Ethernet", [(i * 1000, None if i % 10 == 0 else float(i)) for i in range(1, 101)])
    pc = s.percentiles(0, 200_000)
    vals = sorted(float(i) for i in range(1, 101) if i % 10)
    assert pc[50] == ch.percentile(vals, 50) and pc[99] == ch.percentile(vals, 99)


def test_nice_ceil_and_formats():
    assert ch.nice_ceil(0.3) == 0.5 and ch.nice_ceil(87) == 100 and ch.nice_ceil(101) == 200 and ch.nice_ceil(22) == 25
    assert ch.fmt_value(None, "ms") == "—"
    assert ch.fmt_value(12.34, "ms") == "12.3 ms" and ch.fmt_value(1500, "ms") == "1.50 s"
    assert ch.fmt_value(0.5, "%") == "0.50 %"
    assert ch.fmt_duration(90_000) == "1 min 30 s" and ch.fmt_duration(7_200_000) == "2 h"


def test_time_ticks_aligned_in_sarajevo_time_incl_dst():
    # 2026-03-29 02:00 -> 03:00 DST jump in Europe/Sarajevo
    from datetime import datetime, timezone
    a = int(datetime(2026, 3, 28, 22, 0, tzinfo=timezone.utc).timestamp() * 1000)
    b = a + 12 * HOUR
    ticks, step = ch.time_ticks(a, b, 8)
    assert step >= 3600 and ticks
    for t in ticks:
        assert a <= t <= b
        d = ch.local_dt(t)
        assert d.minute == 0 and d.hour % (step // 3600) == 0
    assert ticks == sorted(set(ticks))
    # short window -> second-level ticks
    t2, s2 = ch.time_ticks(NOW, NOW + 20_000, 6)
    assert s2 <= 5 and all(NOW <= t <= NOW + 20_000 for t in t2)


def test_collect_markers_classifies_and_wraps_records():
    v = make_view()
    ms = ch.collect_markers(v, v["start_ms"], v["end_ms"])
    kinds = sorted(m.kind for m in ms)
    assert kinds == ["change", "incident", "incident", "maintenance", "staff"]
    maint = next(m for m in ms if m.kind == "maintenance")
    assert maint.end_ms - maint.start_ms == 8 * 60_000 and maint.label == "Router firmware update"
    open_inc = next(m for m in ms if m.ongoing)
    assert open_inc.end_ms == v["now_ms"]
    # outside the range -> dropped; wrapped DB records and plain dicts both work
    assert ch.collect_markers(v, 0, 1000) == []
    wrapped = {"incidents": [{"id": "x", "kind": "incident", "ts_ms": 5000, "data": {"title": "T", "start_ms": 5000, "end_ms": 9000}}]}
    m = ch.collect_markers(wrapped, 0, 10_000)[0]
    assert (m.kind, m.start_ms, m.end_ms, m.label) == ("incident", 5000, 9000, "T")
    assert ch.collect_markers({"staff": [{"ts_ms": "bad"}, None, 5]}, 0, 10**13) == []


# ---------------------------------------------------------------- widget
def test_refresh_builds_six_synchronized_panels(panel):
    cv = panel.canvas
    assert [p.spec.key for p in cv.panels] == ["gateway", "tcp", "dns", "loss", "signal", "throughput"]
    assert [p.spec.unit for p in cv.panels] == ["ms", "ms", "ms", "%", "%", "Mbps"]
    assert panel.full_range() == (NOW - 3600_000, NOW) == panel.visible_range()
    assert set(panel._chips) == {"Ethernet", "Wi-Fi"}
    assert len(cv.markers) == 5
    img = panel.grab().toImage()
    assert not img.isNull() and img.width() >= 900
    colors = {img.pixelColor(x, y).rgb() for x in range(0, img.width(), 7) for y in range(0, img.height(), 7)}
    assert len(colors) > 12       # something was actually drawn


def test_empty_and_all_none_views_do_not_invent_data(qapp):
    p = ch.ChartPanel(lambda n, d: None)
    p.resize(700, 420)
    p.refresh({})
    p.grab()
    allnone = {"start_ms": NOW - 60_000, "end_ms": NOW,
               "series": {"gateway": {"Ethernet": [(NOW - 50_000 + i * 1000, None) for i in range(40)]}}}
    p.refresh(allnone)
    img = p.grab()
    assert not img.isNull()
    s = p.canvas.panels[0].series["Ethernet"]
    assert all(v is None for v in s.vs) and s.percentiles(NOW - 60_000, NOW) == {}
    assert s.at(NOW - 20_000, 500)[0] == "gap"
    assert p.canvas.panels[1].series == {}
    p.close()


def test_hover_crosshair_values_and_tolerance(panel):
    cv = panel.canvas
    seen = []
    panel.hovered.connect(seen.append)
    rows = cv._rows()
    x = int(cv._x(NOW - 1_800_000))
    y = int(rows[1].center().y())
    QTest.mouseMove(cv, QPoint(x, y))
    assert seen and cv.hover_t is not None and abs(cv.hover_t - (NOW - 1_800_000)) < 2000
    tip = cv.hover_html(1, cv.hover_t)
    assert "Internet latency" in tip and "ms" in tip and "Ethernet" in tip
    QTest.mouseMove(cv, QPoint(2, y))              # leave the plot (gutter)
    assert cv.hover_t is None and seen[-1] is None
    # inside the silent hole there is no nearest sample -> "none", never a number
    h = cv.panels[1].series["Ethernet"]
    hole_mid = NOW - 3600_000 + int(3600 * 0.30 * 1000) + 45_000
    assert h.at(hole_mid, 1500)[0] == "none"
    html = cv.hover_html(1, hole_mid)
    assert "no samples" in html
    # inside the failure block the sample is a gap, labeled as unsuccessful, not zero
    fail_t = NOW - 3600_000 + int(3600 * 0.55 * 1000) + 30_000
    assert h.at(fail_t, 1500)[0] == "gap"
    assert "no successful sample" in cv.hover_html(1, fail_t)


def test_drag_selection_and_export_action(panel):
    cv = panel.canvas
    y = int(cv._rows()[0].center().y())
    ta, tb = NOW - 2_400_000, NOW - 1_200_000
    xa, xb = int(cv._x(ta)), int(cv._x(tb))
    QTest.mousePress(cv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(xa, y))
    QTest.mouseMove(cv, QPoint((xa + xb) // 2, y))
    QTest.mouseMove(cv, QPoint(xb, y))
    QTest.mouseRelease(cv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(xb, y))
    sel = panel.selection()
    assert sel is not None
    assert abs(sel[0] - ta) < 6000 and abs(sel[1] - tb) < 6000 and sel[0] < sel[1]
    panel.export_selection()
    name, payload = panel.actions[-1]
    assert name == "export" and set(payload) == {"start_ms", "end_ms"}
    assert (payload["start_ms"], payload["end_ms"]) == sel and all(isinstance(v, int) for v in payload.values())
    panel.apply_selection_to_timeline()
    name, payload = panel.actions[-1]
    assert name == "range" and payload["start_ms"] == sel[0] and payload["end_ms"] == sel[1]
    assert payload["seconds"] == round((sel[1] - sel[0]) / 1000)
    # zoom to the selection (local, no action emitted) then reset
    n_actions = len(panel.actions)
    cv.zoom_to_selection()
    assert panel.visible_range() == sel and panel.selection() is None and len(panel.actions) == n_actions
    panel.reset_view()
    assert panel.visible_range() == panel.full_range()


def test_plain_click_clears_selection_and_export_without_selection_uses_view(panel):
    cv = panel.canvas
    panel.set_selection(NOW - 600_000, NOW - 300_000)
    y = int(cv._rows()[0].center().y())
    x = int(cv._x(NOW - 3_000_000))
    QTest.mouseClick(cv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(x, y))
    assert panel.selection() is None
    panel.export_selection()
    assert panel.actions[-1] == ("export", {"start_ms": NOW - 3600_000, "end_ms": NOW})


def test_selection_edge_can_be_resized(panel):
    cv = panel.canvas
    a, b = NOW - 2_000_000, NOW - 1_000_000
    panel.set_selection(a, b)
    y = int(cv._rows()[0].center().y())
    x = int(round(cv._x(b)))
    QTest.mousePress(cv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(x, y))
    QTest.mouseMove(cv, QPoint(x + 80, y))
    QTest.mouseRelease(cv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(x + 80, y))
    sel = panel.selection()
    assert sel[0] == a and sel[1] > b


def test_zoom_pan_reset_and_limits(panel):
    cv = panel.canvas
    full = panel.full_range()
    cv.zoom(0.5)
    a, b = panel.visible_range()
    assert (b - a) == pytest.approx((full[1] - full[0]) / 2, abs=2)
    assert panel.btn_reset.isEnabled() and panel.btn_out.isEnabled()
    cv.pan(10**9)                                   # clamped to the end of the timeline
    assert panel.visible_range()[1] == full[1]
    cv.pan(-10**12)
    assert panel.visible_range()[0] == full[0]
    for _ in range(40):
        cv.zoom(0.5)
    assert panel.visible_range()[1] - panel.visible_range()[0] >= ch.MIN_SPAN_MS
    for _ in range(60):
        cv.zoom(2.0)
    assert panel.visible_range() == full
    cv.zoom(0.5)
    panel.reset_view()
    assert panel.visible_range() == full and not panel.btn_reset.isEnabled()


def test_ctrl_wheel_zooms_around_pointer_and_plain_wheel_passes_through(panel):
    from PySide6.QtCore import QPointF, QPoint as QP
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtCore import QEvent
    cv = panel.canvas
    t = NOW - 900_000
    pos = QPointF(cv._x(t), cv._rows()[0].center().y())

    def wheel(mod):
        ev = QWheelEvent(pos, cv.mapToGlobal(pos), QP(0, 0), QP(0, 120), Qt.MouseButton.NoButton, mod,
                         Qt.ScrollPhase.NoScrollPhase, False)
        cv.wheelEvent(ev)
        return ev

    ev = wheel(Qt.KeyboardModifier.NoModifier)
    assert not ev.isAccepted() and panel.visible_range() == panel.full_range()
    ev = wheel(Qt.KeyboardModifier.ControlModifier)
    assert ev.isAccepted()
    a, b = panel.visible_range()
    assert (b - a) < (panel.full_range()[1] - panel.full_range()[0]) and a < t < b
    frac_before = (t - panel.full_range()[0]) / (panel.full_range()[1] - panel.full_range()[0])
    frac_after = (t - a) / (b - a)
    assert frac_after == pytest.approx(frac_before, abs=0.02)      # point under the pointer stays put


def test_shift_drag_and_axis_drag_pan(panel):
    cv = panel.canvas
    cv.zoom(0.25, NOW - 1_800_000)
    a0, b0 = panel.visible_range()
    rows = cv._rows()
    y_axis = int(rows[-1].bottom() + 8)
    x = int(cv._x((a0 + b0) / 2))
    QTest.mousePress(cv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(x, y_axis))
    QTest.mouseMove(cv, QPoint(x - 60, y_axis))
    QTest.mouseRelease(cv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(x - 60, y_axis))
    a1, b1 = panel.visible_range()
    assert a1 > a0 and (b1 - a1) == pytest.approx(b0 - a0, abs=2)       # dragged left -> later time
    assert panel.selection() is None


def test_legend_filter_and_solo(panel, qapp):
    assert panel.hidden_paths() == set()
    panel._chips["Wi-Fi"].click()
    assert panel.hidden_paths() == {"Wi-Fi"} and not panel._chips["Wi-Fi"].isChecked()
    assert panel.canvas.visible_paths() == ["Ethernet"]
    panel._chips["Wi-Fi"].click()
    assert panel.hidden_paths() == set()
    panel.set_path_visible("Ethernet", False)
    assert panel.hidden_paths() == {"Ethernet"} and not panel._chips["Ethernet"].isChecked()
    panel.refresh(make_view())                       # filter survives refresh
    assert panel.hidden_paths() == {"Ethernet"} and not panel._chips["Ethernet"].isChecked()
    panel.grab()


def test_target_selection_uses_endpoint_series_only_for_that_panel(panel):
    assert panel.targets() == {"tcp": ["1.1.1.1", "9.9.9.9"], "dns": ["8.8.8.8"]}
    agg_len = len(panel.canvas.panels[1].series["Ethernet"])
    panel.set_target("tcp", "1.1.1.1")
    tcp = panel.canvas.panels[1]
    assert tcp.target == "1.1.1.1" and "Wi-Fi" not in tcp.series          # endpoint had Ethernet only: nothing invented
    assert len(tcp.series["Ethernet"]) != 0
    assert panel.canvas.panels[2].target is None                             # dns still aggregate
    panel.grab()
    # target that disappears falls back to aggregate
    v = make_view()
    v["endpoints"] = {}
    panel.refresh(v)
    assert panel.canvas.panels[1].target is None and len(panel.canvas.panels[1].series["Ethernet"]) == agg_len
    assert not panel.btn_targets.isVisible() or panel.targets() == {}


def test_percentile_overlay_toggle_changes_render_and_stays_correct(panel):
    before = panel.grab().toImage()
    panel.set_percentiles(True)
    assert panel.btn_pct.isChecked()
    after = panel.grab().toImage()
    assert before != after
    s = panel.canvas.panels[1].series["Ethernet"]
    pc = s.percentiles(*panel.visible_range())
    assert pc[50] <= pc[95] <= pc[99]
    panel.set_percentiles(False)
    assert not panel.btn_pct.isChecked()


def test_marker_overlay_toggles(panel):
    h_all = panel.canvas.min_height()
    for k in ch.MARKER_KINDS:
        panel.set_marker_visible(k, False)
    assert not panel.canvas._lane_on() and panel.canvas.min_height() < h_all
    panel.set_marker_visible("incident", True)
    assert panel.canvas._lane_on()
    panel.grab()
    # glyph hit-test gives an informative tooltip
    inc = next(m for m in panel.canvas.markers if m.kind == "incident" and not m.ongoing)
    html = panel.canvas.marker_html(inc)
    assert "Internet unreachable" in html and "internet" in html


def test_set_cursor_external_replay(panel):
    seen = []
    t = NOW - 1_000_000
    panel.set_cursor(t)
    assert panel.canvas.cursor_ms == t
    assert "Replay" in panel.status._text
    img1 = panel.grab().toImage()
    panel.set_cursor(None)
    assert panel.canvas.cursor_ms is None
    img2 = panel.grab().toImage()
    assert img1 != img2
    panel.set_cursor(NOW + 10**9)                   # outside the window: ignored visually, no crash
    panel.grab()


def test_refresh_keeps_zoom_while_window_rolls_and_resets_on_range_change(panel):
    v = make_view()
    panel.zoom_to(NOW - 1_800_000, NOW - 1_200_000)
    v2 = make_view()
    v2["start_ms"] += 2000
    v2["end_ms"] += 2000
    panel.refresh(v2)
    assert panel.visible_range() == (NOW - 1_800_000, NOW - 1_200_000)       # absolute time kept
    # pinned to the live edge: window follows
    panel.reset_view()
    panel.canvas.set_view(v2["end_ms"] - 600_000, v2["end_ms"])
    assert panel.canvas.pinned_end
    v3 = make_view()
    v3["start_ms"] += 4000
    v3["end_ms"] += 4000
    panel.refresh(v3)
    assert panel.visible_range()[1] == v3["end_ms"]
    # parent picks another range preset -> zoom resets
    v4 = make_view(seconds=900)
    panel.refresh(v4)
    assert panel.visible_range() == (v4["start_ms"], v4["end_ms"])


def test_language_switch_and_compact_panels(qapp):
    p = ch.ChartPanel(lambda n, d: None, panels=("gateway", "loss"), toolbar=False)
    p.resize(500, 220)
    v = make_view()
    v["language"] = "bs"
    p.refresh(v)
    assert [x.spec.key for x in p.canvas.panels] == ["gateway", "loss"]
    assert p.canvas.tr_("loss") == "Gubitak paketa" and p.btn_reset.text() == "Poništi"
    assert not p._tool_widgets.isVisible()
    p.grab()
    p.close()


def test_small_screen_layout_no_clipping_at_683_logical_px(qapp):
    """1366 px at 200 % scaling = 683 logical px wide."""
    p = ch.ChartPanel(lambda n, d: None)
    p.resize(683, 300)
    p.show()
    p.refresh(make_view())
    qapp.processEvents()
    assert p.minimumSizeHint().width() <= 683
    for w in (p.btn_targets, p.btn_pct, p.btn_markers, p.btn_reset, p.btn_export):
        assert w.geometry().right() <= p.width(), w.text()
    for c in p._chips.values():
        assert c.geometry().right() <= p.width()
    # rows never get smaller than MIN_ROW (the scroll area takes over)
    rows = p.canvas._rows()
    assert all(r.height() >= ch.MIN_ROW - ch.ROW_GAP for r in rows)
    assert p.canvas.height() >= p.canvas.min_height()
    p.close()


def test_large_series_refresh_is_fast_enough(qapp):
    import time
    p = ch.ChartPanel(lambda n, d: None)
    p.resize(1000, 560)
    v = make_view(seconds=6 * 3600)
    t0 = time.perf_counter()
    p.refresh(v)
    p.grab()
    dt = time.perf_counter() - t0
    assert dt < 8.0
    p.close()
