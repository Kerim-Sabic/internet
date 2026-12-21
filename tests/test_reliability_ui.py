"""AnalyticsPage / ReliabilityPage (offscreen Qt, synchronous fake 'work' action, no network)."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.timeutil import MINUTE  # noqa: E402
from app.ui import analytics as ui  # noqa: E402
from app.ui import theme  # noqa: E402
from app.ui.common import prepare_fonts  # noqa: E402
from tests.test_reliability import HOUR, MONDAY, build  # noqa: E402


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    prepare_fonts(a)
    theme.apply(a)
    return a


class Worker:
    """Stands in for the app's background worker: runs fn(db) and then() at once."""

    def __init__(self, db):
        self.db = db
        self.calls = []
        self.other = []

    def __call__(self, name, payload):
        if name != "work":
            self.other.append((name, payload))
            return
        assert set(payload) >= {"fn", "then"}
        self.calls.append(payload.get("label"))
        payload["then"](payload["fn"](self.db))


def view(start, end, **extra):
    return {"start_ms": start, "end_ms": end, "now_ms": end, "settings": {"trading_start": 12,
            "trading_end": 21, "language": "en"}, "series": {}, "incidents": [], "staff": [],
            "changes": [], **extra}


@pytest.fixture
def db(tmp_path):
    def plan(i, path):
        if path == "Ethernet" and 30 <= i < 33:
            return {"down": 60}
        return {"bssid": "ap-two" if i > 90 else "ap-one"} if path == "Wi-Fi" else {}
    return build(tmp_path, 120, plan)


def test_pages_share_one_background_calculation(app, db):
    store = ui.Store()
    work = Worker(db)
    a = ui.AnalyticsPage(work, store)
    r = ui.ReliabilityPage(work, store)
    v = view(MONDAY, MONDAY + 2 * HOUR)
    a.refresh(v)
    r.refresh(v)
    a.refresh(v)
    assert len(work.calls) == 1 and work.calls[0]                     # labelled, computed once
    assert a.content_box.isVisibleTo(a) and r.content_box.isVisibleTo(r)
    assert a.tiles["Ethernet"].value.text() == "97.500%"          # 3 of 120 minutes down
    assert a.tiles["Wi-Fi"].value.text() == "100%"
    assert "1 interruptions" in a.tiles["Ethernet"].sub.text()
    assert a.table.rowCount() >= 10
    assert r.periods.rowCount() == 6 and r.base.rowCount() > 0
    assert r.aps.rowCount() == 2 and r.wifi_tiles[2].value.text() == "1"   # one roam in raw subset
    # a rolling live window within the same minute bucket is not recalculated
    a.refresh(view(MONDAY + 5_000, MONDAY + 2 * HOUR + 5_000))          # same span, rolled 5 s
    assert len(work.calls) == 1
    a._recalculate()
    assert len(work.calls) == 2


def test_live_key_ignores_clock_jitter_and_rolls_by_bucket():
    base = MONDAY + 2 * HOUR
    keys = set()
    # clock-read jitter between start and end, and a window rolled within the same minute
    for jitter_start, jitter_end in ((0, 0), (-3, 0), (0, 4), (7, 2), (1_400, 1_550), (59_000, 59_000)):
        v = view(MONDAY + jitter_start, base + jitter_end, seconds=7200)
        keys.add(ui.range_key(v))
    assert keys == {(MONDAY, base, 12, 21)}                            # one key, one calculation
    # an end just before the boundary belongs to the previous minute bucket (window rolled)
    assert ui.range_key(view(MONDAY - 2, base - 2, seconds=7200))[:2] == (MONDAY - MINUTE, base - MINUTE)
    v = view(MONDAY + 3, base + 1)                                       # no 'seconds' given
    assert ui.range_key(v) == (MONDAY, base, 12, 21)
    assert ui.range_key(view(MONDAY + MINUTE, base + MINUTE, seconds=7200))[1] == base + MINUTE
    short = view(MONDAY + 10_000, MONDAY + 40_000)                     # 30 s, shorter than a bucket
    assert ui.range_key(short)[:2] == (MONDAY + 10_000, MONDAY + 40_000)
    assert ui.range_key(view(MONDAY, MONDAY)) is None
    long = view(MONDAY, MONDAY + 30 * 24 * HOUR + 123)
    k = ui.range_key(long)
    assert k[1] - k[0] == 30 * 24 * HOUR and k[1] % (15 * MINUTE) == 0


def test_filters_language_and_sorting(app, db):
    store = ui.Store()
    page = ui.AnalyticsPage(Worker(db), store)
    page.refresh(view(MONDAY, MONDAY + 2 * HOUR))
    total = page.table.rowCount()
    page.path.setCurrentIndex(1)                                     # Ethernet
    eth = page.table.rowCount()
    assert 0 < eth < total
    assert all(page.table.item(i, 0).text() == "Ethernet" for i in range(eth))
    page.check.setCurrentIndex([k for k, _ in ui.CHECKS].index("dns"))
    assert page.table.rowCount() == 2
    page.path.setCurrentIndex(0)
    page.check.setCurrentIndex(0)
    # numeric sorting uses real values, not the formatted text
    col = 3
    page.table.sortItems(col, Qt.SortOrder.AscendingOrder)
    first = page.table.item(0, col).data(Qt.ItemDataRole.UserRole + 1)
    last = page.table.item(page.table.rowCount() - 1, col).data(Qt.ItemDataRole.UserRole + 1)
    assert first <= last
    bs = view(MONDAY, MONDAY + 2 * HOUR)
    bs["settings"]["language"] = "bs"
    page.refresh(bs)
    assert page.head.itemAt(0).widget().text() == "Analitika"
    assert page.table.horizontalHeaderItem(3).text() == "Dostupnost"
    assert page.path.itemText(0) == "Sve putanje"


def test_empty_and_error_states(app, tmp_path):
    from app.storage import Database
    empty = Database(tmp_path / "empty.db").initialize()
    page = ui.ReliabilityPage(Worker(empty), ui.Store())
    page.refresh(view(MONDAY, MONDAY + HOUR))
    assert page.empty_card.isVisibleTo(page) and not page.content_box.isVisibleTo(page)
    assert "No recorded checks" in page.empty_text.text()
    page2 = ui.AnalyticsPage(Worker(empty), ui.Store())
    page2.refresh({"settings": {}})                                 # no range yet
    assert page2.status.text() == ui.tr("en", "waiting")

    class Broken:
        def rollups(self, *a):
            raise OSError("disk unavailable")
    page3 = ui.AnalyticsPage(Worker(Broken()), ui.Store())
    page3.refresh(view(MONDAY, MONDAY + HOUR))
    assert "disk unavailable" in page3.empty_text.text()


def test_pending_calculation_is_not_duplicated_and_stale_is_replaced(app, db):
    store = ui.Store()
    held = []

    def action(name, payload):
        if name == "work":
            held.append(payload)
    page = ui.AnalyticsPage(action, store)
    page.refresh(view(MONDAY, MONDAY + HOUR))
    page.refresh(view(MONDAY + 10 * MINUTE, MONDAY + 70 * MINUTE))      # range moved while busy
    assert len(held) == 1
    store.pending_since -= store.STALE_S + 1                            # worker never answered
    page.refresh(view(MONDAY + 10 * MINUTE, MONDAY + 70 * MINUTE))
    assert len(held) == 2
    held[1]["then"](held[1]["fn"](db))
    assert page.content_box.isVisibleTo(page)


def test_heatmap_keyboard_and_description(app, db):
    store = ui.Store()
    page = ui.ReliabilityPage(Worker(db), store)
    page.refresh(view(MONDAY, MONDAY + 2 * HOUR))
    hm = page.heat
    assert hm.grid is not None and len(hm.grid) == 7 and len(hm.grid[0]) == 24
    hm.resize(900, hm.sizeHint().height())
    hm.setFocus()
    hm.focus = (0, 0)
    QApplication.sendEvent(hm, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier))
    assert hm.focus == (0, 1)
    assert page.heat_readout.text().startswith("Mon 01:00–02:00")
    assert "Availability" in hm.describe((0, 0)) and "Coverage 100%" in hm.describe((0, 0))
    assert "Unknown" in hm.describe((3, 5))                           # never observed
    assert hm.cell_at(QPointF(hm.LEFT + 1, hm.TOP + 1)) == (0, 0)
    # every metric button either shows data or is disabled
    for i, b in enumerate(page.heat_buttons):
        if b.isVisibleTo(page):
            page._pick_heat(i)
            assert hm.grid is not None
    img = page.heat.grab().toImage()
    assert not img.isNull()


def test_analytics_charts_receive_view_and_basis_mentions_rollups(app, db):
    page = ui.AnalyticsPage(Worker(db), ui.Store())
    v = view(MONDAY, MONDAY + 2 * HOUR)
    page.refresh(v)
    assert page.charts._view is v or page.charts._view
    assert "minute summaries" in page.basis.text()
    assert "P(Wi-Fi down | Ethernet down) = 0.0%" in page.corr_text.text()
    json.dumps(page.store.result)


@pytest.mark.skipif(not os.environ.get("VERA_SHOTS"), reason="screenshots on request (VERA_SHOTS=1)")
@pytest.mark.parametrize("lang", ["en", "bs"])
def test_screenshots_synthetic_30_days(app, tmp_path, lang):
    """Render both pages at 1366x768 against the read-only synthetic database."""
    from app.storage import Database
    from app.view import ViewBuilder
    from tools.benchmark import START
    from app.timeutil import DAY
    synth = Path(__file__).resolve().parents[1] / "qa" / "synthetic-30d" / "offline-only.db"
    if not synth.exists():
        pytest.skip("synthetic DB missing")
    db = Database(synth)
    end = START + 30 * DAY
    v = ViewBuilder(db).fetch(fixed=(START, end), now=end)
    v["settings"]["language"] = lang
    store = ui.Store()
    work = Worker(db)
    out = Path(os.environ.get("VERA_SHOTS_DIR") or tmp_path)
    for cls, name in ((ui.AnalyticsPage, "analytics"), (ui.ReliabilityPage, "reliability")):
        page = cls(work, store)
        page.resize(1366 - 232, 768 - 56)                              # content area beside the shell
        page.show()
        page.refresh(v)
        app.processEvents()
        page.grab().save(str(out / f"{name}-{lang}-viewport.png"))
        page.content.resize(page.viewport().width(), page.content.sizeHint().height())
        app.processEvents()
        page.content.grab().save(str(out / f"{name}-{lang}-full.png"))
        page.close()
    print("shots in", out)
