"""Original line icon set for VERA, drawn with QPainter on a 24-unit grid.

paint(painter, name, rect, color)  draw at any size (crisp at every DPI)
icon(name, color, active)          QIcon backed by a vector engine
NAMES                              every available icon name
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QIconEngine, QPainter, QPainterPath, QPen, QPixmap

P = QPointF
R = QRectF


def _poly(p: QPainter, *pts: tuple[float, float], close: bool = False) -> None:
    path = QPainterPath(P(*pts[0]))
    for q in pts[1:]:
        path.lineTo(P(*q))
    if close:
        path.closeSubpath()
    p.drawPath(path)


def _dot(p: QPainter, x: float, y: float, r: float = 1.1) -> None:
    pen = p.pen()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(pen.color())
    p.drawEllipse(P(x, y), r, r)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(pen)


def _arc(p: QPainter, cx: float, cy: float, r: float, start: float, span: float) -> None:
    path = QPainterPath()
    rect = R(cx - r, cy - r, 2 * r, 2 * r)
    path.arcMoveTo(rect, start)
    path.arcTo(rect, start, span)
    p.drawPath(path)


# ---------------------------------------------------------------- interface icons

def _overview(p, c):
    for x, y in ((3, 3), (13, 3), (3, 13), (13, 13)):
        p.drawRoundedRect(R(x, y, 8, 8), 2, 2)


def _topology(p, c):
    p.drawEllipse(P(12, 5), 2.5, 2.5)
    p.drawEllipse(P(5, 19), 2.5, 2.5)
    p.drawEllipse(P(19, 19), 2.5, 2.5)
    _poly(p, (12, 7.5), (12, 12))
    _poly(p, (5, 16.5), (5, 13.5), (6.5, 12), (17.5, 12), (19, 13.5), (19, 16.5))


def _incidents(p, c):
    _poly(p, (12, 3.5), (21.5, 20), (2.5, 20), close=True)
    _poly(p, (12, 9.5), (12, 14))
    _dot(p, 12, 17)


def _replay(p, c):
    _arc(p, 12, 12, 8.5, 110, 300)
    a = math.radians(110)
    x, y = 12 + 8.5 * math.cos(a), 12 - 8.5 * math.sin(a)
    _poly(p, (x - 3.6, y - 1.0), (x, y), (x - 0.6, y + 3.6))
    path = QPainterPath(P(10.2, 9))
    path.lineTo(P(15, 12))
    path.lineTo(P(10.2, 15))
    path.closeSubpath()
    p.drawPath(path)


def _ethernet(p, c):
    p.drawRoundedRect(R(3.5, 4, 17, 16), 2.5, 2.5)
    _poly(p, (7, 15), (7, 9.5), (17, 9.5), (17, 15), (14.5, 15), (14.5, 17), (9.5, 17), (9.5, 15), close=True)
    for x in (9.5, 12, 14.5):
        _poly(p, (x, 9.5), (x, 11.5))


def _wifi(p, c):
    for r in (4.5, 9, 13.5):
        _arc(p, 12, 20, r, 45, 90)
    _dot(p, 12, 19.6, 1.4)


def _switch(p, c):
    p.drawRoundedRect(R(2.5, 7, 19, 10), 2, 2)
    for x in (5, 8.5, 12):
        p.drawRect(R(x, 11, 2.2, 2.4))
    _dot(p, 18, 12.2, 1.0)


def _router(p, c):
    p.drawRoundedRect(R(3, 12, 18, 7.5), 2, 2)
    _poly(p, (7, 12), (5.5, 5))
    _poly(p, (17, 12), (18.5, 5))
    _dot(p, 7, 15.75, 0.95)
    _dot(p, 10, 15.75, 0.95)
    _poly(p, (14, 15.75), (17.5, 15.75))


def _dns(p, c):
    p.drawRoundedRect(R(3, 3.5, 13, 17), 2, 2)
    for y in (8, 12, 16):
        _poly(p, (6.5, y), (12.5, y))
    _poly(p, (16, 12), (21.5, 12))
    _poly(p, (19, 9.5), (21.5, 12), (19, 14.5))


def _devices(p, c):
    p.drawRoundedRect(R(2.5, 4.5, 13, 10), 1.6, 1.6)
    _poly(p, (9, 14.5), (9, 18.5))
    _poly(p, (6, 19), (12, 19))
    p.drawRoundedRect(R(17, 8, 5, 12), 1.4, 1.4)


def _operations(p, c):
    _poly(p, (3, 9.5), (4.8, 4), (19.2, 4), (21, 9.5), close=True)
    _poly(p, (4.5, 9.5), (4.5, 20.5), (19.5, 20.5), (19.5, 9.5))
    _poly(p, (10, 20.5), (10, 15), (14, 15), (14, 20.5))


def _staff(p, c):
    p.drawEllipse(P(12, 8), 3.6, 3.6)
    path = QPainterPath(P(4.8, 20.5))
    path.cubicTo(P(4.8, 15.6), P(8, 13.8), P(12, 13.8))
    path.cubicTo(P(16, 13.8), P(19.2, 15.6), P(19.2, 20.5))
    p.drawPath(path)


def _changes(p, c):
    _poly(p, (12, 2.5), (12, 8.5))
    p.drawEllipse(P(12, 12), 3.5, 3.5)
    _poly(p, (12, 15.5), (12, 21.5))


def _analytics(p, c):
    _poly(p, (3, 20.5), (21, 20.5))
    for x, top in ((6.5, 13), (12, 6), (17.5, 10)):
        p.drawRoundedRect(R(x - 1.6, top, 3.2, 20.5 - top - 2.5), 1, 1)


def _reliability(p, c):
    path = QPainterPath(P(12, 3))
    path.lineTo(P(19.5, 6))
    path.lineTo(P(19.5, 11.5))
    path.cubicTo(P(19.5, 16), P(16.5, 19.5), P(12, 21))
    path.cubicTo(P(7.5, 19.5), P(4.5, 16), P(4.5, 11.5))
    path.lineTo(P(4.5, 6))
    path.closeSubpath()
    p.drawPath(path)
    _poly(p, (8.8, 12), (11.2, 14.4), (15.4, 9.8))


def _reports(p, c):
    _poly(p, (6, 3), (14, 3), (19, 8), (19, 21), (6, 21), close=True)
    _poly(p, (14, 3), (14, 8), (19, 8))
    _poly(p, (9, 13), (16, 13))
    _poly(p, (9, 16.5), (14, 16.5))


def _health(p, c):
    _poly(p, (2.5, 12.5), (7, 12.5), (9.5, 7), (13.5, 18), (16, 12.5), (21.5, 12.5))


def _settings(p, c):
    path = QPainterPath()
    pts = []
    for k in range(8):
        a = k * 45
        for da, r in ((-15, 7.0), (-8, 9.3), (8, 9.3), (15, 7.0)):
            t = math.radians(a + da)
            pts.append(P(12 + r * math.cos(t), 12 + r * math.sin(t)))
    path.moveTo(pts[0])
    for q in pts[1:]:
        path.lineTo(q)
    path.closeSubpath()
    p.drawPath(path)
    p.drawEllipse(P(12, 12), 3, 3)


def _verification(p, c):
    p.drawEllipse(P(12, 12), 8.8, 8.8)
    _poly(p, (8.3, 12.2), (10.9, 14.8), (15.8, 9.4))


def _raw(p, c):
    p.drawRoundedRect(R(3, 4.5, 18, 15), 2, 2)
    _poly(p, (3, 9.5), (21, 9.5))
    _poly(p, (9, 9.5), (9, 19.5))
    _poly(p, (9, 14.5), (21, 14.5))


def _search(p, c):
    p.drawEllipse(P(10.5, 10.5), 6, 6)
    _poly(p, (15, 15), (20.5, 20.5))


def _export(p, c):
    _poly(p, (4, 14), (4, 19.5), (20, 19.5), (20, 14))
    _poly(p, (12, 15), (12, 3.5))
    _poly(p, (7.5, 8), (12, 3.5), (16.5, 8))


def _flag(p, c):
    _poly(p, (5, 21), (5, 3.5))
    _poly(p, (5, 4), (17.5, 4), (14.8, 8.5), (17.5, 13), (5, 13))


def _chevron_left(p, c):
    _poly(p, (14.5, 6), (8.5, 12), (14.5, 18))


def _chevron_right(p, c):
    _poly(p, (9.5, 6), (15.5, 12), (9.5, 18))


def _chevron_down(p, c):
    _poly(p, (6, 9.5), (12, 15.5), (18, 9.5))


def _sidebar(p, c):
    p.drawRoundedRect(R(3, 4.5, 18, 15), 2.5, 2.5)
    _poly(p, (9, 4.5), (9, 19.5))


def _clock(p, c):
    p.drawEllipse(P(12, 12), 8.8, 8.8)
    _poly(p, (12, 7.2), (12, 12), (15.2, 14))


def _site(p, c):
    path = QPainterPath(P(12, 21))
    path.cubicTo(P(9, 18), P(5, 14), P(5, 9.6))
    path.arcTo(R(5, 2.6, 14, 14), 180, -180)
    path.cubicTo(P(19, 14), P(15, 18), P(12, 21))
    p.drawPath(path)
    p.drawEllipse(P(12, 9.6), 2.6, 2.6)


def _record(p, c):
    pen = p.pen()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(pen.color())
    p.drawEllipse(P(12, 12), 5.5, 5.5)


def _pause(p, c):
    p.drawRoundedRect(R(7, 5, 3, 14), 1, 1)
    p.drawRoundedRect(R(14, 5, 3, 14), 1, 1)


def _stop(p, c):
    p.drawRoundedRect(R(6, 6, 12, 12), 2, 2)


def _play(p, c):
    _poly(p, (8, 5), (19, 12), (8, 19), close=True)


def _calendar(p, c):
    p.drawRoundedRect(R(3.5, 5, 17, 15.5), 2, 2)
    _poly(p, (3.5, 9.8), (20.5, 9.8))
    _poly(p, (8, 3), (8, 6.5))
    _poly(p, (16, 3), (16, 6.5))
    _dot(p, 8.5, 14.5)
    _dot(p, 12, 14.5)


def _close(p, c):
    _poly(p, (6, 6), (18, 18))
    _poly(p, (18, 6), (6, 18))


def _keyboard(p, c):
    p.drawRoundedRect(R(2.5, 6, 19, 12), 2, 2)
    for x in (6, 9.3, 12.6, 15.9):
        _dot(p, x, 10, 0.9)
    _poly(p, (7.5, 14.3), (16.5, 14.3))


def _database(p, c):
    p.drawEllipse(R(5, 3.5, 14, 5))
    _poly(p, (5, 6), (5, 18))
    _poly(p, (19, 6), (19, 18))
    _arc(p, 12, 18, 7, 180, 180)
    path = QPainterPath()
    rect = R(5, 9.5, 14, 5)
    path.arcMoveTo(rect, 180)
    path.arcTo(rect, 180, 180)
    p.drawPath(path)


def _terminal(p, c):
    p.drawRoundedRect(R(2.5, 4.5, 19, 15), 2, 2)
    _poly(p, (6.5, 9.5), (9.5, 12), (6.5, 14.5))
    _poly(p, (11.5, 15), (16.5, 15))


def _check(p, c):
    _poly(p, (5, 12.5), (9.6, 17), (19, 7.5))


def _info(p, c):
    p.drawEllipse(P(12, 12), 8.8, 8.8)
    _poly(p, (12, 11), (12, 16.5))
    _dot(p, 12, 7.8)


def _arrow_right(p, c):
    _poly(p, (4.5, 12), (19, 12))
    _poly(p, (13.5, 6.5), (19, 12), (13.5, 17.5))


def _today(p, c):
    _calendar(p, c)


def _command(p, c):
    p.drawRoundedRect(R(3.5, 3.5, 17, 17), 3.5, 3.5)
    _poly(p, (8.5, 15.5), (12, 8.5), (15.5, 15.5))


def _manager(p, c):
    p.drawRoundedRect(R(3, 4, 18, 7), 2, 2)
    p.drawRoundedRect(R(3, 13, 8, 7), 2, 2)
    p.drawRoundedRect(R(13, 13, 8, 7), 2, 2)


# ---------------------------------------------------------------- device icons (topology)

def _dev_internet(p, c):
    p.drawEllipse(P(12, 12), 9, 9)
    p.drawEllipse(R(8, 3, 8, 18))
    _poly(p, (3, 12), (21, 12))
    _poly(p, (4.6, 7.6), (19.4, 7.6))
    _poly(p, (4.6, 16.4), (19.4, 16.4))


def _dev_ont(p, c):
    p.drawRoundedRect(R(2.5, 11, 19, 8.5), 2, 2)
    _poly(p, (6.2, 11), (4.6, 4))
    _poly(p, (17.8, 11), (19.4, 4))
    for x in (6, 8.4, 10.8):
        _dot(p, x, 15.25, 0.9)
    p.drawRoundedRect(R(14.2, 14, 2.4, 2.5), 0.4, 0.4)
    p.drawRoundedRect(R(17.4, 14, 2.4, 2.5), 0.4, 0.4)


def _dev_switch(p, c):
    p.drawRoundedRect(R(1.5, 7.5, 21, 9), 1.8, 1.8)
    for k in range(5):
        p.drawRect(R(3.6 + 3.2 * k, 12, 2.2, 2.2))
    for k in range(5):
        _dot(p, 4.7 + 3.2 * k, 10.2, 0.55)
    _dot(p, 20, 11.2, 0.85)


def _dev_lan_switch(p, c):
    p.drawRoundedRect(R(1.5, 6, 21, 12), 1.8, 1.8)
    for row in (8.6, 12.8):
        for k in range(6):
            p.drawRect(R(3.4 + 2.9 * k, row, 2.0, 2.0))
    _dot(p, 20.6, 9.6, 0.8)


def _dev_ap(p, c):
    p.drawRoundedRect(R(3, 14, 18, 5.5), 2.75, 2.75)
    _dot(p, 12, 16.75, 0.9)
    _arc(p, 12, 12, 3.6, 40, 100)
    _arc(p, 12, 12, 7.2, 40, 100)


def _dev_printer(p, c):
    p.drawRoundedRect(R(4, 10, 16, 9.5), 2, 2)
    path = QPainterPath(P(7.5, 10))
    path.lineTo(P(7.5, 4.2))
    for k in range(6):
        path.lineTo(P(8.25 + 1.5 * k, 3.2 if k % 2 == 0 else 4.2))
    path.lineTo(P(16.5, 4.2))
    path.lineTo(P(16.5, 10))
    p.drawPath(path)
    _poly(p, (9.6, 6.6), (14.4, 6.6))
    _poly(p, (6.8, 13), (17.2, 13))
    _dot(p, 16.6, 16.3, 0.9)


def _dev_pos(p, c):
    p.drawRoundedRect(R(2.5, 3.5, 14.5, 10.5), 1.8, 1.8)
    _poly(p, (9.75, 14), (9.75, 18))
    _poly(p, (5.5, 19.5), (14, 19.5))
    p.drawRoundedRect(R(17.5, 10, 4.5, 10), 1.2, 1.2)
    _poly(p, (18.8, 12.6), (20.7, 12.6))
    _poly(p, (5.2, 7.2), (10, 7.2))


def _dev_dock(p, c):
    p.drawRoundedRect(R(4, 8.5, 17, 7.5), 2, 2)
    _poly(p, (7, 14), (7, 11.2), (10.6, 11.2), (10.6, 14), (9.6, 14), (9.6, 14.9), (8, 14.9), (8, 14), close=True)
    p.drawRoundedRect(R(13, 11.6, 4.2, 1.8), 0.9, 0.9)
    _poly(p, (4, 12.25), (1.5, 12.25))


def _dev_laptop(p, c):
    p.drawRoundedRect(R(5, 4.5, 14, 10.5), 1.5, 1.5)
    _poly(p, (5, 15), (2.5, 18.5), (21.5, 18.5), (19, 15))
    _poly(p, (10.5, 16.8), (13.5, 16.8))


def _unknown(p, c):
    p.drawRoundedRect(R(4, 4, 16, 16), 3, 3)


_ICONS = {
    "overview": _overview, "topology": _topology, "incidents": _incidents, "replay": _replay,
    "ethernet": _ethernet, "wifi": _wifi, "switch": _switch, "router": _router, "dns": _dns,
    "devices": _devices, "operations": _operations, "staff": _staff, "changes": _changes,
    "analytics": _analytics, "reliability": _reliability, "reports": _reports, "health": _health,
    "settings": _settings, "verification": _verification, "raw": _raw, "search": _search,
    "export": _export, "flag": _flag, "chevron-left": _chevron_left, "chevron-right": _chevron_right,
    "chevron-down": _chevron_down, "sidebar": _sidebar, "clock": _clock, "site": _site,
    "record": _record, "pause": _pause, "stop": _stop, "play": _play, "calendar": _calendar,
    "close": _close, "keyboard": _keyboard, "database": _database, "terminal": _terminal,
    "check": _check, "info": _info, "arrow-right": _arrow_right, "today": _today, "command": _command,
    "manager": _manager,
    "dev-internet": _dev_internet, "dev-ont": _dev_ont, "dev-switch": _dev_switch,
    "dev-lan-switch": _dev_lan_switch, "dev-ap": _dev_ap, "dev-printer": _dev_printer,
    "dev-pos": _dev_pos, "dev-dock": _dev_dock, "dev-laptop": _dev_laptop,
}
NAMES = tuple(_ICONS)


def paint(p: QPainter, name: str, rect: QRectF | QRect, color, weight: float = 1.6) -> None:
    """Draw icon ``name`` centred in ``rect`` with stroke ``weight`` (in 24-grid units)."""
    rect = QRectF(rect)
    s = min(rect.width(), rect.height()) / 24.0
    if s <= 0:
        return
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(rect.center().x() - 12 * s, rect.center().y() - 12 * s)
    p.scale(s, s)
    pen = QPen(QColor(color), weight)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    _ICONS.get(name, _unknown)(p, QColor(color))
    p.restore()


class _Engine(QIconEngine):
    def __init__(self, name: str, color: str, active: str | None, weight: float):
        super().__init__()
        self._name, self._color, self._active, self._weight = name, color, active, weight

    def _col(self, mode, state) -> QColor:
        if mode == QIcon.Mode.Disabled:
            c = QColor(self._color)
            c.setAlphaF(0.45)
            return c
        if self._active and (mode in (QIcon.Mode.Active, QIcon.Mode.Selected) or state == QIcon.State.On):
            return QColor(self._active)
        return QColor(self._color)

    def paint(self, painter, rect, mode, state):  # noqa: D401
        paint(painter, self._name, rect, self._col(mode, state), self._weight)

    def pixmap(self, size, mode, state):
        return self.scaledPixmap(size, mode, state, 1.0)

    def scaledPixmap(self, size, mode, state, scale):  # noqa: N802
        scale = max(1.0, float(scale or 1.0))
        pm = QPixmap(QSize(max(1, round(size.width() * scale)), max(1, round(size.height() * scale))))
        pm.fill(Qt.GlobalColor.transparent)
        pm.setDevicePixelRatio(scale)
        p = QPainter(pm)
        self.paint(p, QRect(0, 0, size.width(), size.height()), mode, state)
        p.end()
        return pm

    def clone(self):
        return _Engine(self._name, self._color, self._active, self._weight)


def icon(name: str, color: str = "#A4B0C2", active: str | None = "#F2F5FA", weight: float = 1.6) -> QIcon:
    return QIcon(_Engine(name, color, active, weight))
