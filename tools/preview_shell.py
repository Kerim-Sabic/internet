"""Offscreen visual QA for the VERA shell, overview and topology.

    python tools/preview_shell.py --state empty --page overview --size 1366x768 --out qa/shell/empty.png
    python tools/preview_shell.py --state fixture --scale 2 ...

States:
  empty    exactly what a first launch shows before any measurement
  fixture  SYNTHETIC values for layout review only; a banner on every screenshot says so
  offsite  fixture values with site_confirmed but view['onsite'] False (topology must stay planned)
  manager  fixture in manager mode
  paused   fixture with view['paused'] True (screen frozen, recording continues)
  live     the real local view, read-only (ViewBuilder over the local database); private, keep in qa/
Screenshots belong in qa/ (git-ignored). Nothing here is ever shown in the real app.
"""
from __future__ import annotations

import argparse
import math
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FIXTURE_BANNER = "PREVIEW FIXTURE · synthetic values for layout review · not measured"


def fixture_view(now_ms: int, onsite: bool = True, mode: str = "engineer") -> dict:
    """Synthetic view for screenshots and tests. Addresses are documentation ranges (RFC 5737)."""
    start = now_ms - 900_000

    def series(base: float, amp: float, gap: tuple[int, int] | None = None, step: int = 5000, none_every: int = 0):
        out = []
        for k, t in enumerate(range(start, now_ms + 1, step)):
            if gap and gap[0] <= t - start < gap[1]:
                continue
            v = base + amp * (0.5 + 0.5 * math.sin(k / 6.0)) + amp * 0.4 * math.sin(k * 1.7)
            out.append((t, None if none_every and k % none_every == 0 else round(max(0.0, v), 2)))
        return out

    eth = {"path": "Ethernet", "index": 12, "guid": "{00000000-0000-0000-0000-000000000001}",
           "name": "Ethernet 2", "description": "Surface Ethernet Adapter", "up": True,
           "address": "192.0.2.24", "prefix": 24, "gateway": "192.0.2.1", "dns": ["192.0.2.1"],
           "speed_mbps": 1000.0, "state": "VERIFIED", "details": {}, "verification": "VERIFIED",
           "gateway_ms": 0.9, "internet_ms": 18.4, "loss": 0.0, "dns_ms": 11.2, "availability": 100.0,
           "coverage": 99.4, "https": "204 in 142 ms", "age_s": 1.2, "history": series(0.8, 0.5)}
    wifi = {"path": "Wi-Fi", "index": 7, "guid": "{00000000-0000-0000-0000-000000000002}",
            "name": "Wi-Fi", "description": "Intel(R) Wi-Fi 6E AX211 160MHz", "up": True,
            "address": "192.0.2.57", "prefix": 24, "gateway": "192.0.2.1", "dns": ["192.0.2.1"],
            "speed_mbps": 286.0, "state": "VERIFIED",
            "details": {"ssid": "Fixture-Guest", "bssid": "02:00:00:00:00:01", "rssi_dbm": -67, "channel": 36},
            "verification": "VERIFIED", "gateway_ms": 6.8, "internet_ms": 41.0, "loss": 2.4, "dns_ms": 24.0,
            "availability": 98.7, "coverage": 97.1, "https": "204 in 388 ms", "age_s": 1.6,
            "history": series(5, 9, gap=(300_000, 360_000))}
    view = {
        "now_ms": now_ms, "start_ms": start, "end_ms": now_ms, "recording": True, "paused": False,
        "session_ms": 5_421_000, "db_ok": True, "mode": mode, "seconds": 900,
        "onsite": onsite,
        "settings": {"site": "Vera Italia", "site_confirmed": True, "external": True, "devices": [
            {"id": "pos-1", "name": "Till 1", "role": "POS", "address": "192.0.2.40", "connection": "TL-SG105E port 2"},
            {"id": "prn-1", "name": "Kitchen printer", "role": "Printer", "address": "192.0.2.51",
             "connection": "Existing switch"},
            {"id": "prn-2", "name": "Bar printer", "role": "Printer", "address": "192.0.2.52",
             "connection": "Existing switch"}]},
        "paths": {"Ethernet": eth, "Wi-Fi": wifi},
        "summary": {"condition": "Degraded", "headline": "Wi-Fi is losing packets; wired POS path is healthy",
                    "diagnosis": "Ethernet reaches the gateway in under 1 ms and the Internet in 18 ms with no loss. "
                                 "Wi-Fi shows 2.4% loss and RTT spikes up to 40 ms at the gateway hop, which points "
                                 "at the wireless segment rather than the ISP line.",
                    "evidence": ["Ethernet: 0 of 180 gateway probes lost in 15 min",
                                 "Wi-Fi: 13 of 540 probes lost, all within the access-point hop",
                                 "Internet RTT on Ethernet steady at 17–20 ms",
                                 "Signal −67 dBm on channel 36"],
                    "missing": ["Access-point logs are not imported", "Printer probes not configured on Wi-Fi"],
                    "action": "Keep the POS on Ethernet. Check the access point near the bar and its channel load.",
                    "confidence": "Medium", "impact": "Wi-Fi devices may see slow card payments and order delays. "
                                                     "The wired POS path is not affected.",
                    "availability": 99.62, "coverage": 98.3, "internet_ms": 18.4, "loss": 0.8, "active": 1,
                    "last_outage_ms": now_ms - 3 * 86_400_000 - 4_200_000, "pos": "Working",
                    "printers": "Working", "internet": "Online"},
        "incidents": [
            {"id": "i3", "title": "Wi-Fi packet loss near the bar", "domain": "Wi-Fi", "status": "active",
             "confidence": "Medium", "start_ms": now_ms - 720_000, "end_ms": None, "paths": ["Wi-Fi"],
             "evidence": [], "missing": [], "action": ""},
            {"id": "i2", "title": "DNS answers slow on the ISP resolver", "domain": "DNS", "status": "resolved",
             "confidence": "High", "start_ms": now_ms - 7_400_000, "end_ms": now_ms - 7_100_000,
             "paths": ["Ethernet", "Wi-Fi"], "evidence": [], "missing": [], "action": ""},
            {"id": "i1", "title": "Internet outage (ISP line down)", "domain": "Internet", "status": "resolved",
             "confidence": "High", "start_ms": now_ms - 3 * 86_400_000 - 4_200_000,
             "end_ms": now_ms - 3 * 86_400_000 - 3_300_000, "paths": ["Ethernet", "Wi-Fi"], "evidence": [],
             "missing": [], "action": ""}],
        "staff": [{"id": "s1", "kind": "staff", "ts_ms": now_ms - 600_000,
                   "data": {"text": "Card terminal slow at the bar", "by": "Waiter", "area": "Bar"}}],
        "changes": [{"id": "c1", "kind": "change", "ts_ms": now_ms - 86_400_000,
                     "data": {"text": "Moved POS to TL-SG105E port 2", "by": "Technician"}}],
        "switch": [], "router": [], "events": [],
        "latest": [
            {"kind": "device", "path": "Ethernet", "target": "pos-1", "outcome": "SUCCESS",
             "verification": "VERIFIED", "latency_ms": 1.4, "finished_ms": now_ms - 1500,
             "details": {"role": "POS"}},
            {"kind": "device", "path": "Wi-Fi", "target": "prn-1", "outcome": "SUCCESS",
             "verification": "VERIFIED", "latency_ms": 7.9, "finished_ms": now_ms - 2500,
             "details": {"role": "Printer"}}],
        "series": {
            "gateway": {"Ethernet": series(0.8, 0.5), "Wi-Fi": series(5, 9, gap=(300_000, 360_000))},
            "tcp": {"Ethernet": series(17, 3), "Wi-Fi": series(30, 14, gap=(300_000, 360_000))},
            "dns": {"Ethernet": series(10, 4), "Wi-Fi": series(20, 10, none_every=23)},
            "loss": {"Ethernet": series(0, 0), "Wi-Fi": series(0, 6, step=30000)},
            "signal": {"Wi-Fi": [(t, -70 + v) for t, v in series(0, 5)]},
            "throughput": {"Ethernet": series(2, 6, step=15000), "Wi-Fi": series(1, 4, step=15000)}},
        "health": {},
    }
    return view


def empty_view(now_ms: int) -> dict:
    return {"now_ms": now_ms, "start_ms": now_ms - 900_000, "end_ms": now_ms, "recording": True, "paused": False,
            "session_ms": 4000, "db_ok": True, "mode": "engineer", "seconds": 900,
            "onsite": False,
            "settings": {"site": "Vera Italia", "site_confirmed": False, "external": False, "devices": []}, "paths": {}, "summary": {},
            "incidents": [], "staff": [], "changes": [], "switch": [], "router": [], "events": [], "latest": [],
            "series": {}, "health": {}}


def gallery():
    """Standard Qt widgets, to check that the theme styles them."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (QCheckBox, QComboBox, QDateTimeEdit, QGridLayout, QGroupBox, QLineEdit,
                                   QProgressBar, QPushButton, QRadioButton, QSlider, QSpinBox, QTableWidget,
                                   QTableWidgetItem, QTabWidget, QTextEdit, QVBoxLayout, QWidget)
    w = QWidget()
    w.refresh = lambda view: None
    g = QGridLayout(w)
    g.setContentsMargins(24, 20, 24, 20)
    g.setSpacing(12)
    b1, b2, b3, b4 = QPushButton("Default"), QPushButton("Primary"), QPushButton("Ghost"), QPushButton("Danger")
    b2.setProperty("kind", "primary")
    b3.setProperty("kind", "ghost")
    b4.setProperty("kind", "danger")
    for i, b in enumerate((b1, b2, b3, b4)):
        g.addWidget(b, 0, i)
    dis = QPushButton("Disabled")
    dis.setEnabled(False)
    g.addWidget(dis, 0, 4)
    le = QLineEdit()
    le.setPlaceholderText("Search devices…")
    g.addWidget(le, 1, 0, 1, 2)
    cb = QComboBox()
    cb.addItems(["Ethernet", "Wi-Fi", "Both paths"])
    g.addWidget(cb, 1, 2)
    sp = QSpinBox()
    sp.setValue(25)
    sp.setSuffix(" m")
    g.addWidget(sp, 1, 3)
    g.addWidget(QDateTimeEdit(), 1, 4)
    c1, c2 = QCheckBox("Notify on outage"), QCheckBox("Disabled option")
    c1.setChecked(True)
    c2.setEnabled(False)
    r1, r2 = QRadioButton("Bosnian"), QRadioButton("English")
    r2.setChecked(True)
    for i, x in enumerate((c1, c2, r1, r2)):
        g.addWidget(x, 2, i)
    pb = QProgressBar()
    pb.setValue(64)
    g.addWidget(pb, 3, 0, 1, 2)
    sl = QSlider(Qt.Orientation.Horizontal)
    sl.setValue(40)
    g.addWidget(sl, 3, 2, 1, 2)
    tabs = QTabWidget()
    tbl = QTableWidget(4, 4)
    tbl.setHorizontalHeaderLabels(["Time", "Path", "Kind", "Outcome"])
    tbl.setAlternatingRowColors(True)
    for r in range(4):
        for c, t in enumerate(("13:0%d:12" % r, "Ethernet", "gateway", "SUCCESS")):
            tbl.setItem(r, c, QTableWidgetItem(t))
    tabs.addTab(tbl, "Table")
    te = QTextEdit()
    te.setPlainText("Plain text editor")
    tabs.addTab(te, "Notes")
    g.addWidget(tabs, 4, 0, 1, 3)
    gb = QGroupBox("Group")
    QVBoxLayout(gb).addWidget(QCheckBox("Inside a group"))
    g.addWidget(gb, 4, 3, 1, 2)
    g.setRowStretch(5, 1)
    return w


def build(state: str, page: str, size: tuple[int, int], now_ms: int, lang: str = ""):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QLabel

    from app.ui import theme
    from app.ui.overview import OverviewPage
    from app.ui.shell import Shell
    from app.ui.topology import TopologyPage

    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    calls = []
    shell = Shell(lambda name, payload: calls.append((name, payload)))
    shell.set_page("overview", OverviewPage(shell._action))
    shell.set_page("topology", TopologyPage(shell._action))
    shell.set_page("settings", gallery())
    if state == "empty":
        view = empty_view(now_ms)
    elif state == "live":
        from app.settings import home
        from app.storage import Database
        from app.view import ViewBuilder
        view = ViewBuilder(Database(home() / "vera.sqlite3")).fetch()
    else:
        view = fixture_view(now_ms, onsite=state != "offsite",
                            mode="manager" if state == "manager" else "engineer")
        view["paused"] = state == "paused"
    if lang:
        view = {**view, "language": lang}
    shell.resize(*size)
    shell.navigate(page)
    shell.refresh(view)
    if state not in ("empty", "live"):
        banner = QLabel(FIXTURE_BANNER, shell)
        banner.setStyleSheet("background: #3A2A00; color: #F5B84B; border: 1px solid #F5B84B; border-radius: 6px;"
                             "padding: 3px 10px; font-size: 11px; font-weight: 600;")
        banner.adjustSize()
        banner.move((shell.width() - banner.width()) // 2, shell.height() - banner.height() - 8)
        banner.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        banner.raise_()
    return app, shell


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="empty", choices=["empty", "fixture", "offsite", "manager", "paused", "live"])
    ap.add_argument("--page", default="overview")
    ap.add_argument("--size", default="1366x768")
    ap.add_argument("--scale", default="1")
    ap.add_argument("--select", default="")
    ap.add_argument("--collapsed", action="store_true")
    ap.add_argument("--scroll", type=int, default=0)
    ap.add_argument("--expand", action="store_true", help="expand the diagnosis card")
    ap.add_argument("--mode", default="", choices=["", "manager", "engineer"])
    ap.add_argument("--lang", default="", choices=["", "en", "bs"], help="override the view language")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ["QT_SCALE_FACTOR"] = a.scale
    from app.timeutil import utc_ms
    w, h = (int(x) for x in a.size.split("x"))
    app, shell = build(a.state, a.page, (w, h), utc_ms(), a.lang)
    shell.show()
    app.processEvents()
    if a.collapsed:
        shell.toggle_sidebar()
    page = shell.pages.get(a.page)
    if a.mode:
        shell.refresh({**shell.view, "mode": a.mode})
    if a.expand and hasattr(page, "diagnosis"):
        page.diagnosis.set_expanded(True)
    if a.select:
        canvas = getattr(page, "canvas", None)
        if canvas is not None:
            canvas.select(a.select)
    if a.scroll and hasattr(page, "scroll"):
        page.scroll.verticalScrollBar().setValue(a.scroll)
    app.processEvents()
    app.processEvents()
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    shell.grab().save(str(out))
    print(out, shell.grab().size().toTuple())


if __name__ == "__main__":
    main()
