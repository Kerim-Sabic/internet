"""Qt equipment pages driven offscreen through the action/view contract (fixtures only)."""
from __future__ import annotations

import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from app.equipment import router as rt  # noqa: E402
from app.equipment import switch as sw  # noqa: E402
from app.ui import equipment_pages as ep  # noqa: E402

T0 = 1_797_800_000_000
H = 3_600_000
MIN = 60_000


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def snap(t, ports, **kw):
    return sw.build_record([sw.PortReading(port=p, admin="enabled", link=l, speed_mbps=s, duplex="full" if s else None,
                                           tx_good=tg, tx_bad=tb, rx_good=rg, rx_bad=rb)
                            for p, l, s, tg, tb, rg, rb in ports], t, kw.pop("source", "paste"), **kw)


@pytest.fixture()
def view():
    s0 = snap(T0, [(1, "up", 1000, 100, 0, 90, 0), (2, "up", 100, 10, 0, 9, 0), (3, "up", 1000, 5, 0, 5, 0)])
    s1 = snap(T0 + H, [(1, "up", 1000, 200, 0, 190, 2), (2, "down", None, 20, 0, 19, 3), (3, "up", 1000, 9, 0, 9, 0)], previous=s0)
    router = rt.build_record(rt.parse_readings("Rx Optical Power: -19.20 dBm\nLOS: Off\nConnection Status: Connected\n"
                                               "LAN2  Up  1000M  Full\nSystem Run Time: 2 hours")["values"], T0 + H, "paste")
    return {"now_ms": T0 + 2 * H, "start_ms": T0 - H, "end_ms": T0 + 2 * H,
            "switch": [{"id": "b", "kind": "switch", "ts_ms": s1["observed_ms"], "data": s1},
                       {"id": "a", "kind": "switch", "ts_ms": s0["observed_ms"], "data": s0}],
            "router": [{"id": "r", "kind": "router", "ts_ms": router["observed_ms"], "data": router}],
            "incidents": [{"id": "i1", "title": "POS unreachable", "domain": "device", "status": "resolved",
                           "start_ms": T0 + 20 * MIN, "end_ms": T0 + 30 * MIN, "paths": ["Ethernet"],
                           "evidence": [], "missing": [], "action": ""}],
            "settings": {"language": "en"}, "paths": {"Ethernet": {"up": True, "speed_mbps": 1000.0}}}


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, name, payload):
        assert isinstance(name, str) and isinstance(payload, dict)
        self.calls.append((name, payload))


def make(cls, app, view=None, width=1400):
    rec = Recorder()
    page = cls(rec)
    page.exec_dialog = lambda d: 0           # no modal loops in tests
    page.confirm = lambda title, text: True
    page.resize(width, 1000)
    page.show()
    page.refresh(view or {})
    app.processEvents()
    return page, rec


def test_switch_page_empty_and_populated(app, view):
    page, rec = make(ep.SwitchPage, app)
    assert "No switch readings" in page.status.text()
    assert page.panel.states == {}
    page.refresh(view)
    app.processEvents()
    assert page.panel.states[2]["link"] == "down" and page.panel.states[1]["error_delta"] == 2
    assert "2 reading(s)" in page.status.text()
    img = page.grab()
    assert not img.isNull() and img.width() >= 1000
    assert rec.calls == []


def test_panel_click_selects_port_and_inspector_shows_exact_values(app, view):
    page, _ = make(ep.SwitchPage, app, view)
    hit = page.panel._hit[2]
    QTest.mouseClick(page.panel, Qt.LeftButton, Qt.NoModifier, QPoint(int(hit.center().x()), int(hit.center().y())))
    app.processEvents()
    assert page.selected == 2 and page.inspector.num.text() == "02"
    rows = {page.inspector.counters.item(r, 0).text(): (page.inspector.counters.item(r, 1).text(),
                                                        page.inspector.counters.item(r, 2).text()) for r in range(4)}
    assert rows["RxBadPkt"] == ("3", "+3") and rows["TxGoodPkt"] == ("20", "+10")
    assert "between the two readings" in page.inspector.note.text()
    QTest.keyClick(page.panel, Qt.Key_Right)
    assert page.selected == 3
    assert "Ethernet adapter" in page.inspector.local.text()


def test_paste_import_saves_record_and_tracks_pending(app, view):
    page, rec = make(ep.SwitchPage, app, view)
    dlg = page.open_import("paste")
    dlg.text.setPlainText("port 1\tEnable\t1000M Full\t300\t0\t290\t2\nport 2\tEnable\t100M Full\t30\t0\t29\t3")
    dlg.parse_text()
    dlg.observed.set_ms(T0 + 90 * MIN)
    dlg.save()
    assert dlg.result() == QDialog.Accepted
    name, payload = rec.calls[-1]
    assert name == "record" and payload["kind"] == "switch" and payload["ts_ms"] == T0 + 90 * MIN
    data = payload["data"]
    json.dumps(data, allow_nan=False)
    assert data["source"] == "paste" and data["edited"] is False
    p1 = data["ports"][0]
    assert p1["tx_good"] == 300 and p1["error_delta"] == 0 and data["prev_id"] == "b"
    assert any(str(r["id"]).startswith("pending-") for r in page.records())
    stored = dict(view, switch=[{"id": "new", "kind": "switch", "ts_ms": data["observed_ms"], "data": data}] + view["switch"])
    page.refresh(stored)
    assert not page._pending


def test_manual_entry_validation_and_edit_flag(app, view):
    page, rec = make(ep.SwitchPage, app, view)
    dlg = page.open_import("manual")
    dlg.grid.cellWidget(0, 1).setCurrentIndex(1)
    dlg.grid.cellWidget(0, 2).setCurrentText("1000M Full")
    dlg.grid.item(0, 3).setText("12.5")
    dlg.save()
    assert rec.calls == [] and "not an exact" in dlg.warn.text()
    dlg.grid.item(0, 3).setText("1,234")
    dlg.event.setCurrentIndex(1)
    dlg.save()
    data = rec.calls[-1][1]["data"]
    assert data["source"] == "manual" and data["event"] == "clear" and data["ports"][0]["tx_good"] == 1234
    assert data["ports"][0]["tx_bad"] is None                 # left empty, never guessed
    paste = page.open_import("paste")
    paste.text.setPlainText("port 1\tEnable\tLink Down\t0\t0\t0\t0")
    paste.parse_text()
    paste.grid.item(0, 3).setText("7")
    paste.save()
    assert rec.calls[-1][1]["data"]["edited"] is True


def test_future_time_rejected(app, view):
    page, rec = make(ep.SwitchPage, app, view)
    dlg = page.open_import("paste")
    dlg.text.setPlainText("port 1\tEnable\tLink Down\t0\t0\t0\t0")
    dlg.parse_text()
    dlg.observed.set_ms(ep.utc_ms() + 24 * H)
    dlg.save()
    assert rec.calls == [] and "future" in dlg.warn.text()


def test_csv_import_multiple_snapshots(app, view, tmp_path):
    page, rec = make(ep.SwitchPage, app, view)
    csv_path = tmp_path / "ports.csv"
    csv_path.write_text("Observed,Port,Status,Link Status,TxGoodPkt,TxBadPkt,RxGoodPkt,RxBadPkt\n"
                        "2026-12-21 10:00:00,1,Enable,1000M Full,100,0,90,0\n"
                        "2026-12-21 11:00:00,1,Enable,1000M Full,150,1,95,0\n", encoding="utf-8")
    dlg = page.open_import("csv")
    dlg.load_csv(str(csv_path))
    assert "2 snapshots" in dlg.multi_label.text() and not dlg.grid.isEnabled()
    dlg.save()
    saved = [c[1]["data"] for c in rec.calls if c[0] == "record"]
    assert len(saved) == 2 and saved[0]["observed_ms"] < saved[1]["observed_ms"]
    assert saved[1]["ports"][0]["error_delta"] == 1 and all(d["source"] == "csv" for d in saved)


def test_ocr_requires_confirmation_and_fills_review(app, view, tmp_path, monkeypatch):
    page, rec = make(ep.SwitchPage, app, view)
    img = tmp_path / "shot.png"
    img.write_bytes(b"fixture")
    called = []

    def fake(path):
        called.append(path)
        return "port 1\tEnable\t1 OOOM Fun\t1O\t0\t9\t0"

    class Sync:
        def __init__(self, target, daemon=None):
            self.target = target

        def start(self):
            self.target()
    monkeypatch.setattr(ep.ocr, "recognise", fake)
    monkeypatch.setattr(ep.threading, "Thread", Sync)
    page.confirm = lambda title, text: False
    dlg = page.open_import("ocr")
    dlg.choose_image(str(img))
    assert called == [] and "cancelled" in dlg.ocr_status.text()
    page.confirm = lambda title, text: True
    dlg.choose_image(str(img))
    app.processEvents()
    assert called and dlg.grid.item(0, 3).text() == "10" and dlg.grid.cellWidget(0, 2).currentText() == "1000M Full"
    dlg.save()
    assert rec.calls[-1][1]["data"]["source"] == "ocr"


def test_cable_test_needs_maintenance_confirmation(app, view):
    page, rec = make(ep.SwitchPage, app, view)
    dlg = page.open_cable()
    dlg.text.setPlainText("port 1\tNormal\t24")
    assert not dlg.save_btn.isEnabled() and "planned cable 25 m" in dlg.preview.text()
    dlg.save()
    assert rec.calls == []
    dlg.confirm_box.setChecked(True)
    assert dlg.save_btn.isEnabled()
    dlg.save()
    data = rec.calls[-1][1]["data"]
    assert data["event"] == "cable_test" and data["ports"] == [] and data["cable_test"][0]["distance_m"] == 24.0


def test_compare_card_and_menu_and_navigation(app, view):
    page, rec = make(ep.SwitchPage, app, view)
    cmp = page.compare
    assert cmp.table.rowCount() == 5 and cmp.table.item(1, 5).text() == "+3"
    assert "POS unreachable" in cmp.incidents.text()
    cmp.swap()
    assert cmp.table.item(1, 5).text() == "+3"                 # order normalised
    opened = []
    page.exec_dialog = lambda d: opened.append(type(d).__name__) or 0
    for action in page.import_btn.menu().actions():
        action.trigger()
    assert opened == ["SwitchImportDialog"] * 4
    page.correlation.findChild(ep.QPushButton).click()
    assert rec.calls[-1] == ("navigate", {"page": "incidents"})
    assert "Port 02: +3 BadPkt" in page.correlation.lines.text()


def test_layout_scales_and_guide(app, view):
    page, _ = make(ep.SwitchPage, app, view, width=900)
    assert page._narrow is True
    assert page.top.getItemPosition(page.top.indexOf(page.inspector))[:2] == (1, 0)
    page.resize(1500, 1000)
    app.processEvents()
    assert page._narrow is False and page.inspector.width() == 450
    page.fit_body()
    assert page.body.minimumHeight() > 900
    shown = []
    page.exec_dialog = lambda d: shown.append(d) or 0
    page.open_guide([ep.guide.SWITCH_READ])
    g = shown[0]
    g.show_lang("bs")
    assert "Očitavanje" in g.text.toPlainText()


def test_router_page_and_imports(app, view):
    page, rec = make(ep.RouterPage, app, view)
    texts = " ".join(w.text() for w in page.findChildren(ep.QLabel))
    assert "-19.20 dBm" in texts and "Connected" in texts and "→ switch port 01 (planned)" in texts
    dlg = page.open_import("paste")
    dlg.text.setPlainText("Rx Optical Power: -20.10 dBm\nSN: 48575443ABCD1234\nPassword: hunter2\nLOS: Off")
    dlg.parse()
    assert "SN" in dlg.dropped.text()
    dlg.observed.set_ms(T0 + 100 * MIN)
    dlg.save()
    name, payload = rec.calls[-1]
    blob = json.dumps(payload, allow_nan=False)
    assert name == "record" and payload["kind"] == "router" and "48575443" not in blob and "hunter2" not in blob
    assert payload["data"]["optical"]["rx_dbm"] == -20.1
    manual = page.open_import("manual")
    assert not manual.save_btn.isEnabled()                    # empty template saves nothing
    log = page.open_import("log")
    log.text.setPlainText("2026-12-21 10:02:00 [Warning] LAN2 link down\n2026-12-21 10:02:05 LAN2 link up")
    log.parse()
    log.save()
    assert rec.calls[-1][1]["data"]["source"] == "log" and len(rec.calls[-1][1]["data"]["log_events"]) == 2
    page.resize(700, 1000)
    app.processEvents()
    assert page._cols == 2
    page.timeline.timeline.grab()


def test_timeline_widget_draws_and_tooltips(app, view):
    tl = ep.EvidenceTimeline()
    tl.resize(900, 200)
    events = ep.evidence.timeline(view["switch"], view["router"])
    tl.set_data(events, view["incidents"], T0 - H, T0 + 2 * H, T0 + 2 * H)
    img = tl.grab()
    assert not img.isNull() and tl._marks
