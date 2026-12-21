"""Overview page tests: honest empty state, data mapping, manager mode, responsive layout, chart slot."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget  # noqa: E402

from app.ui import theme  # noqa: E402
from app.ui.overview import OverviewPage, incident_rows, short_ago  # noqa: E402

NOW = 1_766_318_400_000


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


@pytest.fixture
def page(app):
    calls = []
    p = OverviewPage(lambda n, d: calls.append((n, d)))
    p.calls = calls
    p.resize(1160, 660)
    p.show()
    app.processEvents()
    yield p
    p.close()
    p.deleteLater()


def texts(widget) -> list[str]:
    return [getattr(w, "fullText", w.text)() for w in widget.findChildren(QLabel)]


def full_view(mode="engineer") -> dict:
    series = [(NOW - 10_000 + i * 1000, float(i)) for i in range(10)]
    return {
        "now_ms": NOW, "start_ms": NOW - 900_000, "end_ms": NOW, "recording": True, "paused": False,
        "session_ms": 1000, "db_ok": True, "mode": mode, "seconds": 900, "onsite": True,
        "settings": {"site_confirmed": True, "devices": []},
        "paths": {"Ethernet": {"verification": "VERIFIED", "state": "VERIFIED", "name": "Ethernet 2",
                               "description": "USB adapter", "address": "192.0.2.4", "prefix": 24,
                               "gateway": "192.0.2.1", "dns": ["192.0.2.1"], "speed_mbps": 1000.0,
                               "gateway_ms": 0.8, "internet_ms": 17.0, "loss": 0.0, "dns_ms": 9.0,
                               "availability": 100.0, "coverage": 99.0, "https": "Passed", "age_s": 1.0,
                               "observed_ms": 890_000, "unknown_ms": 10_000, "down_ms": 0,
                               "discovered_state": "PARTIALLY_VERIFIED", "mtu": 1500, "vpn_active": False,
                               "history": series, "details": {}},
                  "Wi-Fi": {"verification": "UNVERIFIED", "details": {"ssid": "Test-SSID", "rssi_dbm": -60}}},
        "summary": {"condition": "Healthy", "headline": "All paths fine", "diagnosis": "Both paths answer.",
                    "evidence": ["e1", "e2"], "missing": ["m1"], "action": "Nothing to do.", "confidence": "High",
                    "impact": "None.", "availability": 99.95, "coverage": 97.0, "internet_ms": 17.0, "loss": 0.1,
                    "active": 0, "last_outage_ms": NOW - 2 * 86_400_000 - 3_600_000, "pos": "Working",
                    "printers": "Working", "internet": "Online"},
        "incidents": [{"id": "1", "title": "ISP outage", "domain": "Internet", "status": "resolved",
                       "start_ms": NOW - 7_200_000, "end_ms": NOW - 6_600_000},
                      {"id": "2", "title": "Wi-Fi loss", "domain": "Wi-Fi", "status": "active",
                       "start_ms": NOW - 60_000, "end_ms": None}],
        "staff": [{"id": "s", "kind": "staff", "ts_ms": NOW - 1000, "data": {"type": "POS froze", "by": "Ana"}}],
        "changes": [{"id": "c", "kind": "change", "ts_ms": NOW - 5000, "data": {"summary": "Moved cable"}}],
        "latest": [], "series": {"tcp": {"Ethernet": series}, "loss": {"Ethernet": [(NOW, None)]}},
    }


def outside_view() -> dict:
    """What the lead's view looks like on a PC that is not on the restaurant network."""
    v = full_view()
    v["onsite"] = False
    v["paths"] = {"Ethernet": {"verification": "WRONG_NETWORK", "state": "WRONG_NETWORK", "name": "Ethernet",
                               "gateway_ms": 1.2, "internet_ms": None, "loss": 0.0, "coverage": 0.0,
                               "availability": None, "https": "Not tested", "age_s": 0.8, "details": {}},
                  "Wi-Fi": {"verification": "DISCONNECTED", "state": "DISCONNECTED", "absent": True, "up": False,
                            "details": {}}}
    v["summary"] = {"condition": "Outside site", "headline": "This is a different network",
                    "diagnosis": "The active gateway differs from the expected site.", "confidence": "CONFIRMED",
                    "impact": "No confirmed operational impact.", "action": "Connect to the restaurant network.",
                    "evidence": ["Ethernet gateway replied in 1.2 ms."],
                    "missing": ["Wi-Fi is not connected.", "Public checks are off.", "POS identity unknown."],
                    "availability": None, "coverage": 0.0, "loss": 0.0, "internet_ms": None, "active": 0,
                    "last_outage_ms": None, "internet": "Not tested", "pos": "Unconfirmed",
                    "printers": "Unconfirmed"}
    v["incidents"], v["series"] = [], {}
    return v


def test_empty_view_shows_dashes_not_numbers(page):
    page.refresh({"now_ms": NOW, "mode": "engineer"})
    for key, m in page.metrics.items():
        assert m.value.fullText() == "—", key
    assert page.diagnosis.headline.text() == "No measurements in this range yet"
    assert not page.diagnosis.next.isVisibleTo(page)
    for p in page.panels.values():
        assert p.empty.isVisibleTo(page)
        assert all(not sp.has_data() for _, sp, _ in p.spark_rows.values())
    assert page.recent_incidents.rows.count() == 1  # the "no incidents" note
    assert page.canvas.evaluation()["site"] == "unknown"
    page.grab()


def test_full_view_maps_fields(page):
    page.refresh(full_view())
    m = page.metrics
    assert m["network"].value.fullText() == "Healthy"
    assert m["pos"].value.fullText() == "Working"
    assert m["availability"].value.fullText() == "99.95%"
    assert m["coverage"].value.fullText() == "97.0%"
    assert m["loss"].value.fullText() == "0.10%"
    assert m["latency"].value.fullText() == "17.0 ms"
    assert m["active"].value.fullText() == "0"
    assert m["outage"].value.fullText() == "2d 1h ago"
    d = page.diagnosis
    assert d.headline.text() == "All paths fine"
    assert d.action_text.text() == "Nothing to do."
    assert d.evidence.items() == ["e1", "e2"] and d.missing.items() == ["m1"]
    assert d.confidence.text() == "High confidence"
    eth = page.panels["Ethernet"]
    shown = texts(eth.grid_host)
    assert "192.0.2.4/24" in shown
    for cap in ("Link speed", "MTU", "Adapter check", "Observed", "Unknown", "HTTPS"):
        assert cap in shown, cap
    assert "Site check" not in shown        # identical to Verification: collapsed
    assert "VPN active" not in shown        # only shown when a VPN is active
    assert "Down" in shown and "0s" in shown
    tcp_row = eth.spark_rows["tcp"]
    assert tcp_row[1].has_data() and tcp_row[2].text() == "9.0 ms"
    assert not eth.spark_rows["gateway"][1].isVisibleTo(page)  # no gateway series: row hidden, nothing guessed
    assert not eth.spark_rows["signal"][1].isVisibleTo(page)
    wifi = page.panels["Wi-Fi"]
    assert wifi.pill.text() == "Unverified" and wifi.pill.tone() == "idle"
    assert "Test-SSID" in texts(wifi.grid_host) and "-60 dBm" in texts(wifi.grid_host)
    page.grab()


def test_outside_site_is_prominent_and_fits(page, app):
    page.refresh(outside_view())
    app.processEvents()
    m = page.metrics
    assert m["network"].value.fullText() == "Outside site"
    assert m["network"].value.color().name().upper() == theme.C.WARN
    assert m["pos"].value.fullText() == "Unconfirmed"
    assert m["outage"].value.fullText() == "None"
    for key in ("network", "pos", "outage", "coverage", "loss"):
        assert not m[key].value.is_elided(), key
    ev = page.canvas.evaluation()
    assert ev["site"] == "off" and {e["state"] for e in ev["edges"].values()} == {"planned"}
    assert page.diagnosis.headline.text() == "This is a different network"
    assert page.diagnosis.confidence.text() == "Confirmed confidence"
    assert page.diagnosis.next.isVisibleTo(page)
    eth, wifi = page.panels["Ethernet"], page.panels["Wi-Fi"]
    assert eth.pill.text() == "Wrong network" and eth.pill.tone() == "warn"
    assert wifi.pill.text() == "Not present" and wifi.pill.tone() == "idle"
    assert "not an outage" in wifi.empty.text()
    page.grab()


def test_laptop_layout_keeps_adapter_headers_above_the_fold(page, app):
    """1366x768 window: the page gets about 1160x660. Ethernet/Wi-Fi headers must be visible."""
    page.refresh(outside_view())
    app.processEvents()
    app.processEvents()
    assert page.metric_columns() == 8 and not page.stacked()
    assert page.canvas.horizontal()
    header = page.panels["Ethernet"].pill
    y = header.mapTo(page, header.rect().bottomLeft()).y()
    assert y <= page.height(), y


def test_responsive_reflow(page, app):
    page.refresh(full_view())
    page.resize(876, 440)
    app.processEvents()
    assert page.metric_columns() == 4 and not page.stacked()
    page.resize(820, 440)
    app.processEvents()
    assert page.stacked()
    page.resize(1700, 900)
    app.processEvents()
    assert page.metric_columns() == 8 and not page.stacked()
    page.grab()


def test_diagnosis_is_compact_and_expandable(page, app):
    v = full_view()
    v["summary"]["evidence"] = [f"evidence line {i}" for i in range(6)]
    v["summary"]["missing"] = [f"unknown {i}" for i in range(4)]
    v["summary"]["diagnosis"] = "A long explanation. " * 30
    page.refresh(v)
    app.processEvents()
    d = page.diagnosis
    assert len(d.evidence.items()) == 3 and len(d.missing.items()) == 2
    assert d.text.is_clamped() and d.text.max_lines() == 2
    assert d.more.isVisibleTo(page) and d.more.text() == "Show all (+5)"
    d.more.click()
    assert d.expanded() and len(d.evidence.items()) == 6 and len(d.missing.items()) == 4
    assert d.text.max_lines() is None and d.more.text() == "Show less"
    d.more.click()
    assert not d.expanded() and len(d.evidence.items()) == 3
    page.refresh(full_view())
    app.processEvents()
    assert not d.more.isVisibleTo(page)


def test_canvas_and_inline_inspector(page):
    page.refresh(full_view())
    page.canvas.select("pos")
    assert page.inspect.isVisibleTo(page)
    assert page.inspect_title.text() == "POS terminal"
    page._open_selected()
    assert page.calls[-1] == ("navigate", {"page": "devices"})
    page.canvas.select("lan2")
    assert page.inspect_title.text() == "Huawei → TL-SG105E"
    assert "25 m CAT6" in page.inspect_text.fullText()
    page.canvas.selected.emit("")
    assert not page.inspect.isVisibleTo(page)


def test_recent_lists(page):
    v = full_view()
    rows = incident_rows(v)
    assert rows[0][0] == "idle" and rows[1][0] == "bad"
    assert "ongoing" in rows[1][3]
    page.refresh(v)
    assert page.recent_staff.rows.count() == 1
    assert "POS froze" in texts(page.recent_staff)   # staff records use data['type']
    assert page.recent_changes.rows.count() == 1


def test_manager_mode(page):
    page.refresh(full_view("manager"))
    assert page.is_manager()
    t = page.manager.tiles
    assert t["internet"].status_text() == "Online"
    assert t["pos"].status_text() == "Working"
    assert t["wifi"].status_text() == "Unverified"
    assert t["recording"].status_text() == "Recording"
    page.refresh({"mode": "manager"})
    assert t["pos"].status_text() == "Not measured"
    assert t["recording"].status_text() == "Unknown"
    page.refresh(full_view("engineer"))
    assert not page.is_manager()


def test_manager_pause_means_screen_only(page):
    v = full_view("manager")
    v["paused"] = True
    page.refresh(v)
    tile = page.manager.tiles["recording"]
    assert tile.status_text() == "Recording" and tile.tone() == "ok"
    assert "Still recording" in tile.sub.fullText()
    v = outside_view()
    v["mode"] = "manager"
    page.refresh(v)
    assert page.manager.tiles["wifi"].status_text() == "Not present"
    assert page.manager.tiles["internet"].status_text() == "Not tested"
    assert page.manager.condition.text() == "Outside site" and page.manager.condition.tone() == "warn"


def test_manager_buttons_send_actions(app):
    calls = []
    p = OverviewPage(lambda n, d: calls.append((n, d)))
    buttons = {b.text(): b for b in p.manager.findChildren(QPushButton)}
    buttons["Report a problem"].click()
    buttons["Today's summary"].click()
    buttons["Incidents"].click()
    assert calls == [("report", {}), ("today", {}), ("navigate", {"page": "incidents"})]
    p.deleteLater()


def test_set_chart_places_widget_below(page):
    w = QWidget()
    page.set_chart(w)
    assert w.parent() is not None and page.chart_card.isVisibleTo(page)
    w2 = QWidget()
    page.set_chart(w2)
    assert w.parent() is None


def test_bad_values_do_not_crash(page):
    v = full_view()
    v["summary"].update(availability="n/a", loss=float("nan"), active=None, last_outage_ms=None, evidence=None)
    v["paths"]["Ethernet"]["age_s"] = "x"
    v["paths"]["Wi-Fi"] = None
    v["incidents"] = [None, {"data": {"title": "From record", "start_ms": NOW - 1000}}]
    v["series"] = {"tcp": {"Ethernet": [("t", 1), (NOW, "bad"), None]}, "dns": None}
    page.refresh(v)
    assert page.metrics["availability"].value.fullText() == "—"
    assert page.metrics["loss"].value.fullText() == "—"
    page.refresh({"summary": [], "paths": "x", "series": 3, "mode": "manager"})
    page.refresh({"summary": [], "paths": "x", "series": 3})


def test_lead_vocabulary(page):
    v = full_view()
    v["summary"].update(condition="Local only", confidence="CONFIRMED", pos="No reply", printers="Unconfirmed")
    v["incidents"][1]["status"] = "RECOVERED"
    page.refresh(v)
    assert page.diagnosis.confidence.text() == "Confirmed confidence"
    assert page.diagnosis.confidence.tone() == "ok"
    assert page.metrics["pos"].value.color().name().upper() == theme.C.BAD
    assert incident_rows(v)[1][0] == "idle"


def test_short_ago():
    assert short_ago(None, NOW) == "—"
    assert short_ago(NOW - 30_000, NOW) == "just now"
    assert short_ago(NOW - 5 * 60_000, NOW) == "5m ago"
    assert short_ago(NOW - 2 * 3_600_000 - 300_000, NOW) == "2h 05m ago"
