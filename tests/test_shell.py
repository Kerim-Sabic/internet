"""Shell, theme and icon tests (offscreen Qt, no network, no sleeps)."""
from __future__ import annotations

import datetime as dt
import logging
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import QDateTime, QDate, QRectF, Qt, QTime  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from app.timeutil import ZONE  # noqa: E402
from app.ui import icons, theme  # noqa: E402
from app.ui.shell import (AUTO_COLLAPSE, GROUPS, MIN_SIZE, PAGES, PAUSE_LABEL, RANGES, RESUME_LABEL,  # noqa: E402
                          CommandPalette, RangeDialog, Shell, Sidebar, match, sarajevo_ms)

ALL_KEYS = ['overview', 'topology', 'incidents', 'replay', 'ethernet', 'wifi', 'switch', 'router', 'dns',
            'devices', 'operations', 'staff', 'changes', 'analytics', 'reliability', 'reports', 'health',
            'settings', 'verification', 'raw']


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


class Page(QWidget):
    def __init__(self, fail: bool = False):
        super().__init__()
        self.views: list[dict] = []
        self.fail = fail

    def refresh(self, view: dict) -> None:
        self.views.append(view)
        if self.fail:
            raise RuntimeError("boom")


@pytest.fixture
def shell(app):
    calls: list[tuple[str, dict]] = []
    s = Shell(lambda name, payload: calls.append((name, payload)))
    s.calls = calls
    yield s
    s.close()
    s.deleteLater()


def view(**kw) -> dict:
    v = {"now_ms": 1_766_318_400_000, "start_ms": 1_766_317_500_000, "end_ms": 1_766_318_400_000,
         "recording": True, "paused": False, "session_ms": 65_000, "db_ok": True, "mode": "engineer",
         "seconds": 900, "settings": {}, "summary": {}}
    v.update(kw)
    return v


# ---------------------------------------------------------------- contract

def test_all_board_page_keys_are_in_sidebar_groups():
    keys = [k for _, items in GROUPS for k, _, _ in items]
    assert sorted(keys) == sorted(ALL_KEYS)
    assert [g for g, _ in GROUPS] == ["Overview", "Infrastructure", "Business", "Intelligence", "System"]
    for _, ic in PAGES.values():
        assert ic in icons.NAMES


def test_navigate_sets_current_and_refreshes_only_current(shell):
    a, b = Page(), Page()
    shell.set_page("overview", a)
    shell.set_page("topology", b)
    shell.navigate("overview")
    assert shell.current_key == "overview"
    v = view()
    shell.refresh(v)
    shell.refresh(v)
    assert len(a.views) == 2 and b.views == []
    shell.navigate("topology")
    assert shell.current_key == "topology"
    assert b.views == [v]  # immediately refreshed with the last view
    assert shell.stack.currentWidget() is b
    assert shell.sidebar.buttons["topology"].isChecked()


def test_set_page_replaces_widget(shell):
    a, b = Page(), Page()
    shell.set_page("overview", a)
    shell.navigate("overview")
    shell.refresh(view())
    shell.set_page("overview", b)
    assert shell.stack.currentWidget() is b
    assert len(b.views) == 1
    assert shell.stack.indexOf(a) < 0


def test_navigate_unknown_page_shows_placeholder(shell):
    shell.navigate("raw")
    assert shell.current_key == "raw"
    assert shell.stack.currentWidget() is not None


def test_sidebar_click_requests_navigation_without_switching(shell):
    shell.set_page("overview", Page())
    shell.navigate("overview")
    shell.sidebar.buttons["wifi"].click()
    assert shell.calls[-1] == ("navigate", {"page": "wifi"})
    assert shell.current_key == "overview"


def test_top_bar_actions(shell):
    shell.topbar.export.click()
    shell.topbar.report.click()
    shell.topbar.site.click()
    shell.subbar.ranges.buttons["1h"].click()
    shell.subbar.mode.buttons["manager"].click()
    assert ("export", {}) in shell.calls
    assert ("report", {}) in shell.calls
    assert ("navigate", {"page": "settings"}) in shell.calls
    assert ("range", {"seconds": 3600}) in shell.calls
    assert ("mode", {"mode": "manager"}) in shell.calls
    for name, payload in shell.calls:
        assert isinstance(name, str) and isinstance(payload, dict)


def test_range_presets_match_spec():
    assert [k for k, _ in RANGES] == ["1m", "5m", "15m", "1h", "6h", "24h", "7d", "30d"]
    assert dict(RANGES)["30d"] == 30 * 86400


def test_chrome_reflects_view(shell):
    shell.refresh(view(summary={"condition": "Degraded", "headline": "Wi-Fi loss", "active": 2},
                       settings={"site": "Vera Italia"}, seconds=3600))
    assert shell.topbar.condition.text() == "Degraded"
    assert shell.topbar.condition.tone() == "warn"
    assert shell.topbar.recording.text() == "Recording · 1m 05s"
    assert not shell.topbar.paused.isVisibleTo(shell)
    assert shell.subbar.ranges.current() == "1h"
    assert shell.subbar.mode.current() == "engineer"
    assert shell.sidebar.buttons["incidents"].badge == ("2", "bad")
    assert "Vera Italia" in shell.topbar.site.text() and "Sarajevo" in shell.topbar.site.text()
    shell.refresh(view(seconds=1234, recording=False, db_ok=False))
    assert shell.subbar.ranges.current() is None
    assert shell.subbar.custom.isChecked()
    assert shell.topbar.recording.text() == "Not recording"
    assert shell.sidebar.db_line.text() == "Database unavailable"
    assert shell.sidebar.buttons["incidents"].badge is None


def test_empty_view_shows_no_invented_state(shell):
    shell.refresh({})
    assert shell.topbar.condition.text() == "No data yet"
    shell.refresh({"now_ms": 1})
    assert shell.topbar.condition.tone() == "idle"


def test_failing_page_and_failing_action_do_not_crash(shell, caplog):
    shell.set_page("overview", Page(fail=True))
    shell.navigate("overview")
    with caplog.at_level(logging.ERROR):
        shell.refresh(view())
    assert "failed to refresh" in caplog.text
    bad = Shell(lambda n, p: (_ for _ in ()).throw(ValueError("x")))
    with caplog.at_level(logging.ERROR):
        bad.topbar.export.click()
    assert "action export failed" in caplog.text
    bad.deleteLater()


def test_sidebar_collapse(shell):
    shell.toggle_sidebar()
    assert shell.sidebar.collapsed and shell.sidebar.width() == shell.sidebar.NARROW
    assert all(b.collapsed for b in shell.sidebar.buttons.values())
    shell.toggle_sidebar()
    assert not shell.sidebar.collapsed and shell.sidebar.width() == shell.sidebar.wide


def test_shortcuts_registered(shell):
    keys = [k for k, _ in shell.shortcuts]
    for k in ("Ctrl+K", "Ctrl+1", "Ctrl+M", "Ctrl+B", "Ctrl+E", "Ctrl+Shift+R", "Alt+1", "Alt+8", "Ctrl+/"):
        assert k in keys
    assert len(keys) == len(set(keys))


def test_pause_is_never_labelled_as_pausing_the_recording(shell):
    """action('pause') freezes the screen only; the recorder keeps running."""
    shell.refresh(view(paused=False))
    labels = [a[0] for a in shell.recording_actions() if a]
    assert PAUSE_LABEL in labels and "Pause recording" not in labels and "Resume recording" not in labels
    assert PAUSE_LABEL == "Pause live updates" and RESUME_LABEL == "Resume live updates"
    titles = [c.title for c in shell.commands()]
    assert PAUSE_LABEL in titles and not any("ause recording" in t for t in titles)
    shell.refresh(view(paused=True))
    assert shell.topbar.recording.text().startswith("Recording")        # still recording
    assert shell.sidebar.rec_line.text().startswith("Recording")
    assert shell.topbar.paused.isVisibleTo(shell)
    assert RESUME_LABEL in [a[0] for a in shell.recording_actions() if a]
    shell.topbar.paused.click()
    assert shell.calls[-1] == ("pause", {})
    by_action = {a[4]: a for a in shell.recording_actions() if a}
    assert by_action["start"][3] is False and by_action["stop"][3] is True
    shell.refresh(view(recording=False))
    by_action = {a[4]: a for a in shell.recording_actions() if a}
    assert by_action["start"][3] is True and by_action["stop"][3] is False
    assert not shell.topbar.paused.isVisibleTo(shell)


def test_minimum_size_fits_1080p_at_200_percent(shell):
    assert MIN_SIZE[0] <= 960 and MIN_SIZE[1] <= 510
    assert shell.minimumWidth() <= 960 and shell.minimumHeight() <= 510


def test_sidebar_auto_collapses_when_narrow_and_respects_manual_choice(shell, app):
    shell.show()
    shell.resize(1366, 768)
    app.processEvents()
    assert not shell.sidebar.collapsed and shell.sidebar.width() == Sidebar.COMPACT
    shell.resize(AUTO_COLLAPSE - 20, 600)
    app.processEvents()
    app.processEvents()  # the rail's inner layout settles on the next event-loop pass
    assert shell.sidebar.collapsed and shell.sidebar.width() == Sidebar.NARROW
    assert all(b.width() <= Sidebar.NARROW for b in shell.sidebar.buttons.values())  # icons stay on the rail
    shell.toggle_sidebar()                      # manual expand while narrow
    shell.resize(AUTO_COLLAPSE - 40, 600)
    app.processEvents()
    assert not shell.sidebar.collapsed          # not overridden until the threshold is crossed again
    shell.resize(1700, 900)
    app.processEvents()
    assert not shell.sidebar.collapsed and shell.sidebar.width() == Sidebar.WIDE
    shell.resize(*MIN_SIZE)
    app.processEvents()
    assert shell.sidebar.collapsed
    assert shell.topbar.level == 2 and shell.topbar.report.text() == "Report"
    assert shell.topbar.report.accessibleName() == "Report a problem"
    shell.grab()
    shell.hide()


def test_chrome_fits_at_minimum_size(shell, app):
    """Nothing in the two bars may be pushed outside the window at the smallest size."""
    shell.set_page("overview", Page())
    shell.navigate("overview")
    shell.show()
    shell.resize(*MIN_SIZE)
    app.processEvents()
    shell.refresh(view(summary={"condition": "Outside site"}, paused=True))
    app.processEvents()
    for bar, names in ((shell.topbar, ("site", "condition", "paused", "clock", "recording", "search", "export",
                                       "report")),
                       (shell.subbar, ("title", "ranges", "custom", "mode"))):
        for name in names:
            w = getattr(bar, name)
            right = w.mapTo(shell, w.rect().topRight()).x()
            assert right <= shell.width(), (name, right)
            assert w.width() >= w.minimumSizeHint().width() - 1, name
    shell.hide()


def test_mode_toggle_sends_opposite(shell):
    shell.refresh(view(mode="manager"))
    shell._toggle_mode()
    assert shell.calls[-1] == ("mode", {"mode": "engineer"})


# ---------------------------------------------------------------- palette and range

def test_fuzzy_match_ranks():
    assert match("", "anything") == 0
    assert match("wif", "Go to Wi-Fi") is not None
    assert match("zzz", "Go to Wi-Fi") is None
    assert match("go", "Go to DNS") > match("dns", "Go to DNS")


def test_palette_filters_and_runs(shell):
    pal = shell.open_palette()
    assert isinstance(pal, CommandPalette)
    assert len(pal.visible_titles()) == len(shell.commands())
    pal.input.setText("raw")
    assert pal.visible_titles()[0] == "Go to Raw data"
    pal.input.setText("report")
    assert pal.visible_titles()[0] == "Report a problem"
    pal._run_item(pal.list.item(0))
    assert shell.calls[-1] == ("report", {})
    pal.input.setText("30d")
    pal._run_item(pal.list.item(0))
    assert shell.calls[-1] == ("range", {"seconds": 2592000})


def test_sarajevo_conversion_handles_winter_and_summer():
    assert sarajevo_ms(dt.datetime(2026, 12, 21, 12, 0)) == int(
        dt.datetime(2026, 12, 21, 11, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
    assert sarajevo_ms(dt.datetime(2026, 7, 1, 12, 0)) == int(
        dt.datetime(2026, 7, 1, 10, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
    q = QDateTime(QDate(2026, 12, 21), QTime(8, 30))
    assert sarajevo_ms(q) == int(dt.datetime(2026, 12, 21, 8, 30, tzinfo=ZONE).timestamp() * 1000)


def test_custom_range_dialog_sends_ms(shell, app):
    now = 1_766_318_400_000
    shell.refresh(view(now_ms=now, start_ms=now - 3_600_000, end_ms=now))
    dlg = shell.open_custom_range()
    assert isinstance(dlg, RangeDialog)
    a, b = dlg.values()
    assert b - a == 3_600_000
    assert abs(b - now) < 60_000
    dlg._two_h()
    dlg._apply()
    assert shell.calls[-1][0] == "range"
    payload = shell.calls[-1][1]
    assert set(payload) == {"start_ms", "end_ms"} and payload["end_ms"] - payload["start_ms"] == 7_200_000


def test_custom_range_rejects_inverted(app):
    now = 1_766_318_400_000
    dlg = RangeDialog(now, now - 60_000, now)
    dlg._apply()
    assert dlg.result() != RangeDialog.DialogCode.Accepted
    assert "after" in dlg.error.text()


# ---------------------------------------------------------------- theme and icons

@pytest.mark.parametrize("text,expected", [
    ("Healthy", "ok"), ("OK", "ok"), ("Online", "ok"), ("VERIFIED", "ok"), ("Degraded", "warn"),
    ("PARTIALLY_VERIFIED", "warn"), ("Outage", "bad"), ("Offline", "bad"), ("NO_GATEWAY", "bad"),
    ("Unknown", "idle"), ("UNVERIFIED", "idle"), ("", "idle"), (None, "idle"), ("Not measured", "idle"),
    ("Something odd", "idle"),
    # strings the lead's history/model produce
    ("Outside site", "warn"), ("WRONG_NETWORK", "warn"), ("Wrong network", "warn"), ("VPN_INTERFERENCE", "warn"),
    ("Check results", "warn"), ("No reply", "bad"), ("Checks failed", "bad"), ("CONFIRMED FAILURE", "bad"),
    ("Working", "ok"), ("Reachable", "ok"), ("Replied", "ok"), ("Passed", "ok"), ("RECOVERED", "ok"),
    ("Unconfirmed", "idle"), ("Not tested", "idle"), ("Local only", "idle"), ("Observing", "idle"),
    ("Paused", "idle"), ("DISCONNECTED", "idle"), ("INITIALIZING", "idle"), ("ADAPTER_DISABLED", "idle"),
    ("USB · outside network", "idle"), ("INSUFFICIENT EVIDENCE", "idle")])
def test_tone(text, expected):
    assert theme.tone(text) == expected


def test_formatting_never_invents_values():
    assert theme.fmt_ms(None) == "—"
    assert theme.fmt_ms(float("nan")) == "—"
    assert theme.fmt_ms(12.345) == "12.3 ms"
    assert theme.fmt_ms(250.4) == "250 ms"
    assert theme.fmt_pct(None) == "—"
    assert theme.fmt_pct(99.996, 2) != "100.00%"
    assert theme.fmt_pct(100, 2) == "100.00%"
    assert theme.fmt_value(None, "Mbps") == "—"
    assert theme.fmt_value(1000.0, "Mbps", 0) == "1000 Mbps"
    assert theme.ago(None, 5) == "—"
    assert theme.ago(1000, 3000) == "just now"


def test_sparkline_segments_break_on_none_and_gaps():
    pts = [(0, 1.0), (1000, 2.0), (2000, None), (3000, 3.0), (4000, 3.0), (60_000, 4.0), (61_000, 5.0)]
    segs = theme.Sparkline.segments(pts)
    assert [len(s) for s in segs] == [2, 2, 2]
    assert theme.Sparkline.segments([]) == []
    assert theme.Sparkline.segments([(0, None)]) == []


def test_sparkline_paints_with_and_without_data(app):
    sp = theme.Sparkline()
    sp.resize(200, 26)
    sp.set_data([], 0, 10)
    assert not sp.has_data()
    sp.grab()
    sp.set_data([(0, 1), (1, None), (2, 3), ("bad",), (3, "x")], 0, 3)
    assert sp.has_data()
    sp.grab()


def test_fonts_are_loaded_even_on_a_fontless_platform(app):
    from PySide6.QtGui import QFontDatabase
    assert "Segoe UI" in QFontDatabase.families() or os.name != "nt"
    assert theme.ensure_fonts() == 0  # already present: nothing is loaded twice


def test_fit_label_shrinks_before_eliding(app):
    lb = theme.FitLabel("0.00%", px=23, min_px=14)
    lb.resize(100, lb.height())
    assert lb.fitted_px() == 23 and not lb.is_elided()
    lb.setText("Outside site")
    assert 14 <= lb.fitted_px() < 23 and not lb.is_elided()
    lb.setText("An extremely long condition string that cannot fit")
    assert lb.fitted_px() == 14 and lb.is_elided()
    lb.grab()


def test_clamp_label_limits_lines(app):
    lb = theme.ClampLabel("word " * 80, max_lines=2)
    lb.resize(200, 60)
    assert lb.line_count() > 2 and lb.is_clamped()
    assert lb.heightForWidth(200) == 2 * lb.fontMetrics().lineSpacing()
    lb.set_max_lines(None)
    assert not lb.is_clamped() and lb.heightForWidth(200) > 2 * lb.fontMetrics().lineSpacing()
    lb.setText("")
    assert lb.heightForWidth(200) == 0
    lb.grab()


def test_stylesheet_fully_resolved():
    qss = theme.stylesheet()
    assert "@" not in qss
    assert "url(" in qss


def test_widgets_styled_by_theme(app):
    from PySide6.QtWidgets import QCheckBox, QComboBox, QSpinBox, QTableWidget
    for cls in (QCheckBox, QComboBox, QSpinBox, QTableWidget):
        w = cls()
        w.resize(160, 60)
        w.grab()
    cb = QCheckBox("x")
    cb.setChecked(True)
    cb.resize(80, 24)
    img = cb.grab().toImage()
    blue = QColor(theme.C.ETH)
    assert any(QColor(img.pixel(x, y)).blue() > 200 and QColor(img.pixel(x, y)).red() < 140
               for x in range(min(24, img.width())) for y in range(img.height())), "check box should be accent"
    assert blue.isValid()


@pytest.mark.parametrize("name", icons.NAMES)
def test_every_icon_draws(app, name):
    img = QImage(48, 48, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    icons.paint(p, name, QRectF(0, 0, 48, 48), "#FFFFFF")
    p.end()
    painted = sum(1 for x in range(48) for y in range(48) if img.pixelColor(x, y).alpha() > 0)
    assert painted > 20


def test_icon_engine_scales(app):
    ic = icons.icon("wifi")
    pm = ic.pixmap(icons.QSize(16, 16), 2.0)
    assert pm.width() == 32 and pm.devicePixelRatio() == 2.0
