"""Renders ChartPanel screenshots offscreen. Written to a temp dir; set VERA_QA_SHOTS=<dir> (e.g. qa/charts)
to keep them for visual inspection."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tempfile
from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.ui import charts as ch
from tests.test_charts import NOW, make_view, qapp  # noqa: F401  (fixture re-export)


def _out(_unused=None) -> Path:
    d = os.environ.get("VERA_QA_SHOTS")
    p = Path(d) if d else Path(tempfile.mkdtemp(prefix="vera_chart_"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def _shot(w, path: Path, scale: float = 1.0) -> None:
    QApplication.processEvents()
    img = QImage(int(w.width() * scale), int(w.height() * scale), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(0)
    p = QPainter(img)
    p.scale(scale, scale)
    w.render(p, QPoint(0, 0))
    p.end()
    assert img.save(str(path))


def _mk(w, h, seconds=3600, step_s=1, **kw):
    p = ch.ChartPanel(lambda n, d: None, **kw)
    p.resize(w, h)
    p.show()
    p.refresh(make_view(seconds=seconds, step_s=step_s))
    QApplication.processEvents()
    return p


def test_shots_full_and_interactive(qapp):
    out = _out()
    p = _mk(1100, 640)
    _shot(p, out / "01_full_default.png")
    p.set_percentiles(True)
    cv = p.canvas
    xa, xb = int(cv._x(NOW - 2_400_000)), int(cv._x(NOW - 1_500_000))
    y = int(cv._rows()[1].center().y())
    QTest.mousePress(cv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(xa, y))
    QTest.mouseMove(cv, QPoint(xb, y))
    QTest.mouseRelease(cv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(xb, y))
    p.set_cursor(NOW - 600_000)
    _shot(p, out / "02_percentiles_selection_cursor.png")
    p.clear_selection()
    p.set_cursor(None)
    QTest.mouseMove(cv, QPoint(int(cv._x(NOW - 1_980_000)), y))
    _shot(p, out / "03_hover.png")
    p.set_percentiles(False)
    p.zoom_to(NOW - 2_100_000, NOW - 1_700_000)
    _shot(p, out / "04_zoomed.png")
    p.close()


def test_shots_1366_at_200_percent_and_bosnian(qapp):
    out = _out()
    p = _mk(683, 330)
    _shot(p, out / "05_683x330_at_2x.png", 2.0)
    p.resize(683, 420)
    p.set_language("bs")
    p.set_percentiles(True)
    _shot(p, out / "06_683x420_bs_2x.png", 2.0)
    p.close()
    q = _mk(640, 300, seconds=7 * 86400, step_s=60, panels=("gateway", "tcp", "loss"), toolbar=False)
    _shot(q, out / "07_compact_week_3panels.png", 1.0)
    q.close()
    assert all((out / n).exists() for n in ("05_683x330_at_2x.png", "06_683x420_bs_2x.png"))


def test_shot_ethernet_only_with_target_and_hidden_wifi(qapp):
    out = _out()
    p = ch.ChartPanel(lambda n, d: None)
    p.resize(900, 520)
    p.show()
    v = make_view(wifi=False)
    for k in v["series"]:
        v["series"][k].pop("Wi-Fi", None)
    p.refresh(v)
    p.set_target("tcp", "9.9.9.9")
    p.set_target("dns", "8.8.8.8")
    _shot(p, out / "08_ethernet_only_targets.png")
    assert set(p._chips) == {"Ethernet"} and "Wi-Fi" not in p.canvas.panels[4].series
    p.close()
