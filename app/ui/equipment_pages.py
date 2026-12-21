"""Switch (TL-SG105E V5.40) and Router (Huawei HG8247U) evidence pages.

UI contract: each page is a QWidget built with __init__(self, action) and
updated with refresh(view).  Pages only read the view and emit
action('record', {'kind', 'ts_ms', 'data'}) / action('navigate', {'page'}).
Nothing here connects to equipment, polls the network or stores credentials.
"""
from __future__ import annotations

import datetime as dt
import threading
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QDate, QDateTime, QObject, QPointF, QRectF, QSize, Qt, QTime, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetrics, QLinearGradient, QPainter,
                           QPainterPath, QPen)
from PySide6.QtWidgets import (QAbstractItemView, QBoxLayout, QCheckBox, QComboBox, QDateTimeEdit,
                               QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QMenu, QMessageBox, QPlainTextEdit, QPushButton,
                               QScrollArea, QSizePolicy, QTableWidget, QTableWidgetItem, QTextBrowser,
                               QToolButton, QToolTip, QVBoxLayout, QWidget)

from app.equipment import evidence, guide, hardware, ocr
from app.equipment import router as rt
from app.equipment import switch as sw
from app.equipment.common import (SITE_TZ, SOURCES, age_text, fmt_int, fmt_ratio, local_text,
                                  utc_ms)

Action = Callable[[str, dict], None]

C = {"bg0": "#080B11", "bg1": "#0B1018", "bg2": "#101620", "bg3": "#141C28", "bg4": "#192331",
     "line": "#222D3C", "line2": "#354156", "text": "#F2F5FA", "text2": "#A4B0C2", "text3": "#79899F",
     "eth": "#579DFF", "wifi": "#A78BFA", "inet": "#4CC9D9", "ok": "#36D399", "warn": "#F5B84B",
     "crit": "#FF626B"}
SEV = {"ok": C["ok"], "warning": C["warn"], "critical": C["crit"], "info": C["inet"], "neutral": C["text3"]}
PLANES = (("optical", "Optical"), ("wan", "WAN"), ("local", "Local links"),
          ("forwarding", "Forwarding"), ("management", "Management"))
MONO = "Consolas"
PENDING_TIMEOUT_MS = 60_000

STYLE = f"""
QWidget#EquipmentPage, QWidget#EqBody, QDialog#EquipmentDialog {{ background: {C['bg1']}; }}
QScrollArea#EqScroll {{ background: {C['bg1']}; border: none; }}
QLabel {{ color: {C['text']}; font-family: 'Segoe UI'; font-size: 13px; background: transparent; }}
QLabel[role="title"] {{ font-size: 24px; font-weight: 600; }}
QLabel[role="muted"] {{ color: {C['text2']}; }}
QLabel[role="faint"] {{ color: {C['text3']}; font-size: 12px; }}
QLabel[role="card"] {{ color: {C['text3']}; font-size: 11px; font-weight: 600; letter-spacing: 0.6px; }}
QLabel[role="big"] {{ font-size: 22px; font-weight: 600; font-family: '{MONO}'; }}
QLabel[role="warn"] {{ color: {C['warn']}; font-size: 12px; }}
QFrame#EqCard {{ background: {C['bg2']}; border: 1px solid {C['line']}; border-radius: 8px; }}
QPushButton, QToolButton {{ background: {C['bg3']}; color: {C['text']}; border: 1px solid {C['line2']};
    border-radius: 6px; padding: 5px 12px; font-family: 'Segoe UI'; font-size: 13px; }}
QPushButton:hover, QToolButton:hover {{ background: {C['bg4']}; border-color: {C['eth']}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {C['bg2']}; }}
QPushButton:checked {{ background: {C['bg4']}; border-color: {C['eth']}; color: {C['text']}; }}
QPushButton[primary="true"] {{ background: {C['eth']}; color: {C['bg0']}; border: 1px solid {C['eth']}; font-weight: 600; }}
QPushButton[primary="true"]:hover {{ background: #6FAEFF; }}
QPushButton:disabled, QToolButton:disabled {{ color: {C['text3']}; border-color: {C['line']}; background: {C['bg2']}; }}
QPushButton[primary="true"]:disabled {{ background: {C['bg3']}; color: {C['text3']}; border-color: {C['line']}; }}
QPushButton[seg="true"] {{ padding: 3px 10px; font-size: 12px; border-radius: 5px; }}
QToolButton::menu-indicator {{ image: none; width: 0; }}
QTableWidget {{ background: {C['bg1']}; alternate-background-color: {C['bg2']}; color: {C['text']};
    border: 1px solid {C['line']}; border-radius: 6px; gridline-color: {C['line']};
    selection-background-color: {C['bg4']}; selection-color: {C['text']}; font-family: 'Segoe UI'; font-size: 12px; }}
QTableWidget::item {{ padding: 0 6px; }}
QHeaderView::section {{ background: {C['bg3']}; color: {C['text3']}; border: none; border-bottom: 1px solid {C['line']};
    padding: 4px 6px; font-size: 11px; font-weight: 600; }}
QTableCornerButton::section {{ background: {C['bg3']}; border: none; }}
QComboBox, QLineEdit, QPlainTextEdit, QDateTimeEdit, QTextBrowser {{ background: {C['bg1']}; color: {C['text']};
    border: 1px solid {C['line2']}; border-radius: 6px; padding: 4px 6px; font-family: 'Segoe UI'; font-size: 13px;
    selection-background-color: {C['eth']}; selection-color: {C['bg0']}; }}
QComboBox:focus, QLineEdit:focus, QPlainTextEdit:focus, QDateTimeEdit:focus {{ border-color: {C['eth']}; }}
QComboBox QAbstractItemView {{ background: {C['bg3']}; color: {C['text']}; border: 1px solid {C['line2']};
    selection-background-color: {C['bg4']}; }}
QComboBox::drop-down, QDateTimeEdit::drop-down {{ border: none; width: 18px; }}
QMenu {{ background: {C['bg3']}; color: {C['text']}; border: 1px solid {C['line2']}; padding: 4px; }}
QMenu::item {{ padding: 6px 18px; border-radius: 4px; }}
QMenu::item:selected {{ background: {C['bg4']}; }}
QCheckBox {{ color: {C['text']}; font-family: 'Segoe UI'; font-size: 13px; spacing: 8px; }}
QCheckBox::indicator {{ width: 15px; height: 15px; border: 1px solid {C['line2']}; border-radius: 4px; background: {C['bg1']}; }}
QCheckBox::indicator:checked {{ background: {C['eth']}; border-color: {C['eth']}; }}
QTableWidget QComboBox {{ border: none; border-radius: 0; background: transparent; padding: 2px 6px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {C['line2']}; border-radius: 4px; min-height: 30px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {C['line2']}; border-radius: 4px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QToolTip {{ background: {C['bg3']}; color: {C['text']}; border: 1px solid {C['line2']}; padding: 4px; }}
"""


# --- small building blocks ----------------------------------------------------------

def qc(hex_: str, alpha: int = 255) -> QColor:
    c = QColor(hex_)
    c.setAlpha(alpha)
    return c


def label(text: str = "", role: str | None = None, wrap: bool = False, select: bool = False) -> QLabel:
    w = QLabel(text)
    if role:
        w.setProperty("role", role)
    w.setWordWrap(wrap)
    if select:
        w.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return w


def set_pill(w: QLabel, text: str, color: str) -> QLabel:
    w.setText(text)
    w.setStyleSheet(f"QLabel {{ color: {color}; background: {qc(color, 34).name(QColor.HexArgb)};"
                    f" border: 1px solid {qc(color, 90).name(QColor.HexArgb)}; border-radius: 9px;"
                    f" padding: 1px 8px; font-size: 11px; font-weight: 600; }}")
    return w


def pill(text: str, color: str) -> QLabel:
    w = QLabel()
    w.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
    return set_pill(w, text, color)


def clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.hide()               # hide now: deleteLater only runs when the event loop returns
            w.setParent(None)
            w.deleteLater()
        elif item.layout():
            clear_layout(item.layout())


class Card(QFrame):
    def __init__(self, title: str = "", right: QWidget | None = None):
        super().__init__()
        self.setObjectName("EqCard")
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(14, 12, 14, 14)
        self.box.setSpacing(8)
        self.head = QHBoxLayout()
        self.head.setSpacing(8)
        self.title = label(title.upper(), "card", wrap=True)
        self.head.addWidget(self.title, 1)
        self.head.addStretch(1)
        if right:
            self.head.addWidget(right)
        if title or right:
            self.box.addLayout(self.head)


def make_table(columns: list[str], mono: tuple[int, ...] = (), stretch: int | None = None) -> QTableWidget:
    t = QTableWidget(0, len(columns))
    t.setHorizontalHeaderLabels(columns)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(26)
    t.setAlternatingRowColors(True)
    t.setShowGrid(False)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setFocusPolicy(Qt.StrongFocus)
    t.setWordWrap(False)
    h = t.horizontalHeader()
    h.setHighlightSections(False)
    h.setSectionResizeMode(QHeaderView.ResizeToContents)
    h.setMinimumSectionSize(48)
    if stretch is not None:
        h.setSectionResizeMode(stretch, QHeaderView.Stretch)
    else:
        h.setStretchLastSection(True)
    t._mono = set(mono)
    t._hscroll = stretch is None
    t.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    return t


def fill_table(t: QTableWidget, rows: list[list], colors: list[list[str | None]] | None = None,
               max_rows: int = 12, tips: list[str] | None = None) -> None:
    t.setUpdatesEnabled(False)
    t.setRowCount(len(rows))
    mono = QFont(MONO)
    mono.setPointSizeF(9.5)
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            item = QTableWidgetItem("" if value is None else str(value))
            if c in t._mono:
                item.setFont(mono)
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if colors and colors[r] and c < len(colors[r]) and colors[r][c]:
                item.setForeground(QColor(colors[r][c]))
            if tips and tips[r]:
                item.setToolTip(tips[r])
            t.setItem(r, c, item)
    shown = max(1, min(len(rows), max_rows))
    t.setFixedHeight(t.horizontalHeader().sizeHint().height() + shown * 26 + 4 + (12 if t._hscroll else 0))
    t.setUpdatesEnabled(True)


def seg_buttons(options: list[tuple[str, str]], current: str, on_change: Callable[[str], None]) -> QWidget:
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    buttons = {}

    def pick(key):
        for k, b in buttons.items():
            b.setChecked(k == key)
        on_change(key)

    for key, text in options:
        b = QPushButton(text)
        b.setProperty("seg", True)
        b.setCheckable(True)
        b.setChecked(key == current)
        b.clicked.connect(lambda _=False, k=key: pick(k))
        lay.addWidget(b)
        buttons[key] = b
    w.buttons = buttons
    return w


def compact_link(p: dict) -> str:
    """Vendor 'Actual' style: '1000MF', '100MH', 'LinkDown'."""
    if p.get("link") == "down":
        return "LinkDown"
    if p.get("link") == "up":
        return f"{p['speed_mbps']}M{(p.get('duplex') or '?')[0].upper()}" if p.get("speed_mbps") else "Up"
    return "?"


def short_time(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000, SITE_TZ).strftime("%d.%m %H:%M")


def site_now_qdatetime() -> QDateTime:
    now = dt.datetime.now(SITE_TZ)
    return QDateTime(QDate(now.year, now.month, now.day), QTime(now.hour, now.minute, now.second))


def qdatetime_to_ms(q: QDateTime) -> int:
    """Interpret the edit's wall-clock fields as Europe/Sarajevo local time."""
    d, t = q.date(), q.time()
    value = dt.datetime(d.year(), d.month(), d.day(), t.hour(), t.minute(), t.second(), tzinfo=SITE_TZ)
    return int(value.timestamp() * 1000)


def ms_to_qdatetime(ms: int) -> QDateTime:
    v = dt.datetime.fromtimestamp(ms / 1000, SITE_TZ)
    return QDateTime(QDate(v.year, v.month, v.day), QTime(v.hour, v.minute, v.second))


class _Relay(QObject):
    done = Signal(str, str)


# --- physical switch panel ------------------------------------------------------------

class SwitchPanel(QWidget):
    """Front view of the TL-SG105E drawn from the datasheet picture (S2).

    Ports 1–5 left to right, port 5 in its own frame, Power LED on the right.
    The device LEDs are drawn unlit: VERA cannot observe them.  Colour on a
    port comes only from the latest operator reading.
    """
    portClicked = Signal(int)

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumWidth(430)
        self.setMinimumHeight(220)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setAccessibleName("TL-SG105E front panel")
        self.states: dict[int, dict] = {}
        self.plan = {p["port"]: p for p in hardware.port_plan()}
        self.selected = 1
        self.hover: int | None = None
        self._slots: dict[int, QRectF] = {}
        self._hit: dict[int, QRectF] = {}

    def sizeHint(self) -> QSize:
        return QSize(720, self._height_for(720))

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, w: int) -> int:
        return self._height_for(w)

    @staticmethod
    def _chassis_h(w: int) -> float:
        return max(138.0, min(196.0, (w - 16) * 0.24))

    @staticmethod
    def _slot_w(w: int) -> float:
        return ((w - 16) - 18 - 86 - 12) / 5

    def _height_for(self, w: int) -> int:
        return int(8 + self._chassis_h(w) + 10 + self._band_h(self._slot_w(w) - 4) + 6)

    # port labels: fitted or wrapped, never elided
    def _role_font(self, text: str, width: float) -> tuple[QFont, bool]:
        for size in (9.0, 8.5, 8.0, 7.5):
            f = QFont("Segoe UI")
            f.setPointSizeF(size)
            f.setBold(True)
            if QFontMetrics(f).horizontalAdvance(text) <= width:
                return f, False
        return f, True

    @staticmethod
    def _small_font(width: float) -> QFont:
        f = QFont("Segoe UI")
        f.setPointSizeF(8.0 if width >= 96 else 7.5)
        return f

    @staticmethod
    def _wrapped_h(font: QFont, text: str, width: float) -> int:
        flags = Qt.AlignHCenter | Qt.TextWordWrap
        if any(QFontMetrics(font).horizontalAdvance(word) > width for word in text.split()):
            flags = Qt.AlignHCenter | Qt.TextWrapAnywhere
        return QFontMetrics(font).boundingRect(0, 0, max(1, int(width)), 2000, flags, text).height()

    def _label_texts(self, port: int) -> tuple[str, str, str]:
        plan = self.plan.get(port, {})
        length = plan.get("length_m")
        cable = " ".join(x for x in ((f"{length:g} m" if length else ""), plan.get("cable") or "") if x) or "no cable planned"
        return f"{port:02d} · {plan.get('role', '')}", plan.get("peer") or "Unassigned", cable

    def _band_h(self, width: float) -> int:
        best = 0
        for port in hardware.SWITCH["port_order"]:
            role, peer, cable = self._label_texts(port)
            rf, _ = self._role_font(role, width)
            sf = self._small_font(width)
            h = self._wrapped_h(rf, role, width) + 2 + self._wrapped_h(sf, peer, width) + self._wrapped_h(sf, cable, width)
            best = max(best, h)
        return best + 6 + 17

    def set_data(self, states: dict[int, dict], plan: list[dict], selected: int) -> None:
        self.states = states
        self.plan = {p["port"]: p for p in plan}
        self.selected = selected
        self.setMinimumHeight(self._height_for(max(self.width(), self.minimumWidth())))
        self.updateGeometry()
        self.update()

    # geometry
    def _layout(self):
        w = self.width()
        m = 8.0
        ch = self._chassis_h(w)
        chassis = QRectF(m, m, w - 2 * m, ch)
        top = chassis.top() + 40
        bottom = chassis.bottom() - 30
        left = chassis.left() + 18
        avail = chassis.width() - 18 - 86
        gap = 12.0
        slot_w = (avail - gap) / 5
        slots = {}
        for i, port in enumerate(hardware.SWITCH["port_order"]):
            x = left + i * slot_w + (gap if port == 5 else 0)
            slots[port] = QRectF(x, top, slot_w, bottom - top)
        return chassis, slots

    def resizeEvent(self, e):
        self.setMinimumHeight(self._height_for(self.width()))
        super().resizeEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        chassis, slots = self._layout()
        self._slots = slots
        # chassis
        grad = QLinearGradient(chassis.topLeft(), chassis.bottomLeft())
        grad.setColorAt(0, QColor("#1C2533"))
        grad.setColorAt(1, QColor("#131A25"))
        p.setPen(QPen(QColor(C["line2"]), 1))
        p.setBrush(QBrush(grad))
        p.drawRoundedRect(chassis, 10, 10)
        p.setPen(QPen(qc("#FFFFFF", 14), 1))
        p.drawLine(QPointF(chassis.left() + 10, chassis.top() + 1.5), QPointF(chassis.right() - 10, chassis.top() + 1.5))
        # printed text
        f = QFont("Segoe UI", 10)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(C["text"]))
        p.drawText(QRectF(chassis.left() + 18, chassis.top() + 10, 200, 20), Qt.AlignLeft | Qt.AlignVCenter, "TL-SG105E")
        fm = QFontMetrics(f)
        x2 = chassis.left() + 18 + fm.horizontalAdvance("TL-SG105E") + 10
        f2 = QFont("Segoe UI", 9)
        p.setFont(f2)
        p.setPen(QColor(C["text2"]))
        p.drawText(QRectF(x2, chassis.top() + 10, 320, 20), Qt.AlignLeft | Qt.AlignVCenter, "5-Port Gigabit Easy Smart Switch")
        f3 = QFont("Segoe UI", 7)
        p.setFont(f3)
        p.setPen(QColor(C["text3"]))
        s5 = slots[5]
        if QFontMetrics(f3).horizontalAdvance("10M/100M") + 4 <= s5.width() / 2:   # printed LED legend, only when it fits
            p.drawText(QRectF(s5.left(), chassis.top() + 22, s5.width() / 2, 14), Qt.AlignCenter, "1000M")
            p.drawText(QRectF(s5.center().x(), chassis.top() + 22, s5.width() / 2, 14), Qt.AlignCenter, "10M/100M")
        # port frames: 1–4 share a frame, 5 has its own
        frame_pen = QPen(QColor("#3A4658"), 1)
        p.setPen(frame_pen)
        p.setBrush(QColor("#202A38"))
        g1 = QRectF(slots[1].left(), slots[1].top(), slots[4].right() - slots[1].left(), slots[1].height())
        p.drawRoundedRect(g1.adjusted(-3, -3, 3, 3), 5, 5)
        p.drawRoundedRect(slots[5].adjusted(-3, -3, 3, 3), 5, 5)
        for port, r in slots.items():
            self._draw_port(p, port, r)
        # power LED (unlit, not observed)
        pw = QRectF(chassis.right() - 56, slots[1].center().y() + 6, 18, 9)
        p.setPen(QPen(QColor(C["line2"]), 1))
        p.setBrush(QColor("#0E141D"))
        p.drawRoundedRect(pw, 2, 2)
        p.setFont(QFont("Segoe UI", 8))
        p.setPen(QColor(C["text3"]))
        p.drawText(QRectF(pw.center().x() - 30, pw.bottom() + 4, 60, 14), Qt.AlignCenter, "Power")
        # port numbers printed under jacks
        p.setFont(QFont("Segoe UI", 9))
        p.setPen(QColor(C["text2"]))
        for port, r in slots.items():
            p.drawText(QRectF(r.left(), chassis.bottom() - 26, r.width(), 18), Qt.AlignCenter, str(port))
        # evidence labels under chassis
        self._hit = {}
        band = self._band_h(self._slot_w(self.width()) - 4)
        for port, r in slots.items():
            self._draw_label(p, port, QRectF(r.left() + 2, chassis.bottom() + 10, r.width() - 4, band))
            self._hit[port] = QRectF(r.left() - 4, r.top() - 6, r.width() + 8, chassis.bottom() + 10 + band - r.top())
        p.end()

    def _draw_port(self, p: QPainter, port: int, slot: QRectF) -> None:
        st = self.states.get(port) or {}
        link = st.get("link")
        admin = st.get("admin")
        has = bool(st)
        # LED wells above jack: left '1000M', right '10M/100M' (unlit)
        led_w, led_h = min(16.0, slot.width() * 0.16), 6.0
        p.setPen(QPen(QColor(C["line2"]), 1))
        p.setBrush(QColor("#0E141D"))
        p.drawRoundedRect(QRectF(slot.left() + 8, slot.top() + 5, led_w, led_h), 2, 2)
        p.drawRoundedRect(QRectF(slot.right() - 8 - led_w, slot.top() + 5, led_w, led_h), 2, 2)
        # jack: RJ45 opening, latch keyway on top (as in the datasheet picture)
        jh = slot.height() - 22
        jw = min(slot.width() - 16, jh * 1.3)
        jack = QRectF(slot.center().x() - jw / 2, slot.top() + 16, jw, jh)
        key_w = jack.width() * 0.42
        path = QPainterPath()
        path.moveTo(jack.left(), jack.top() + 6)
        path.lineTo(jack.center().x() - key_w / 2, jack.top() + 6)
        path.lineTo(jack.center().x() - key_w / 2, jack.top())
        path.lineTo(jack.center().x() + key_w / 2, jack.top())
        path.lineTo(jack.center().x() + key_w / 2, jack.top() + 6)
        path.lineTo(jack.right(), jack.top() + 6)
        path.lineTo(jack.right(), jack.bottom())
        path.lineTo(jack.left(), jack.bottom())
        path.closeSubpath()
        if link == "up":
            edge, width_ = QColor(C["ok"]), 1.8
        elif link == "down":
            edge, width_ = QColor(C["line2"]), 1.2
        else:
            edge, width_ = QColor(C["text3"]), 1.0
        pen = QPen(edge, width_)
        if not has:
            pen.setStyle(Qt.DashLine)
        p.setPen(pen)
        p.setBrush(QColor(C["bg0"]))
        p.drawPath(path)
        # contacts
        p.setPen(QPen(qc("#9C8A52", 120 if link == "up" else 70), 1))
        n = 8
        cx0 = jack.center().x() - jack.width() * 0.28
        step = jack.width() * 0.56 / (n - 1)
        y1 = jack.bottom() - jack.height() * 0.34
        for i in range(n):
            x = cx0 + i * step
            p.drawLine(QPointF(x, y1), QPointF(x, jack.bottom() - 4))
        if admin == "disabled":
            p.save()
            p.setClipPath(path)
            p.setPen(QPen(qc(C["text3"], 150), 1))
            k = -jack.height()
            while k < jack.width():
                p.drawLine(QPointF(jack.left() + k, jack.bottom()), QPointF(jack.left() + k + jack.height(), jack.top()))
                k += 7
            p.restore()
        # selection / hover ring
        if port == self.selected or port == self.hover:
            ring = QPen(QColor(C["eth"]) if port == self.selected else qc(C["text2"], 120), 2 if port == self.selected else 1)
            p.setPen(ring)
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(slot.adjusted(1, 1, -1, -1), 5, 5)
        # BadPkt increase badge (evidence from readings, not an LED)
        err = st.get("error_delta")
        if err:
            r = 7.5
            c = QPointF(slot.right() - 6, slot.top() + 2)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(C["warn"]))
            p.drawEllipse(c, r, r)
            p.setPen(QColor(C["bg0"]))
            f = QFont("Segoe UI", 7)
            f.setBold(True)
            p.setFont(f)
            p.drawText(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r), Qt.AlignCenter, "!")
        if st.get("discontinuity"):
            c = QPointF(slot.left() + 6, slot.top() + 2)
            p.setPen(QPen(QColor(C["warn"]), 1.4))
            p.setBrush(QColor(C["bg1"]))
            p.drawEllipse(c, 6, 6)
            p.drawLine(QPointF(c.x() - 3, c.y()), QPointF(c.x() + 3, c.y()))

    def _draw_label(self, p: QPainter, port: int, r: QRectF) -> None:
        st = self.states.get(port) or {}
        sel = port == self.selected
        role, peer, cable = self._label_texts(port)
        width = r.width()
        y = r.top()
        rf, _ = self._role_font(role, width)
        sf = self._small_font(width)
        for text, font, color in ((role, rf, C["eth"] if sel else C["text"]), (peer, sf, C["text2"]), (cable, sf, C["text3"])):
            h = self._wrapped_h(font, text, width)
            flags = Qt.AlignHCenter | Qt.AlignTop | (Qt.TextWrapAnywhere if any(
                QFontMetrics(font).horizontalAdvance(w) > width for w in text.split()) else Qt.TextWordWrap)
            p.setFont(font)
            p.setPen(QColor(color))
            p.drawText(QRectF(r.left(), y, width, h + 1), int(flags), text)
            y += h + (2 if font is rf else 0)
        # state chip
        if not st:
            text, color = "No reading", C["text3"]
        elif st.get("admin") == "disabled":
            text, color = "Disabled", C["text3"]
        elif st.get("link") == "up":
            text, color = sw.link_text(st), C["ok"]
        elif st.get("link") == "down":
            text, color = "Link down", C["text2"]
        else:
            text, color = "Unknown", C["text3"]
        f3 = QFont("Segoe UI", 8)
        f3.setBold(True)
        p.setFont(f3)
        fm3 = QFontMetrics(f3)
        if fm3.horizontalAdvance(text) + 14 > width and st.get("link") in ("up", "down"):
            text = compact_link(st)                     # vendor 'Actual' style, e.g. 1000MF
        if fm3.horizontalAdvance(text) + 14 > width:
            f3.setPointSizeF(7.0)
            p.setFont(f3)
            fm3 = QFontMetrics(f3)
        cw = min(width, fm3.horizontalAdvance(text) + 14)
        chip = QRectF(r.center().x() - cw / 2, y + 6, cw, 17)
        p.setPen(QPen(qc(color, 110), 1))
        p.setBrush(qc(color, 30))
        p.drawRoundedRect(chip, 8.5, 8.5)
        p.setPen(QColor(color))
        p.drawText(chip, Qt.AlignCenter, text)

    def _port_at(self, pos) -> int | None:
        for port, r in self._hit.items():
            if r.contains(QPointF(pos)):
                return port
        return None

    def mouseMoveEvent(self, e):
        port = self._port_at(e.position())
        if port != self.hover:
            self.hover = port
            self.setCursor(Qt.PointingHandCursor if port else Qt.ArrowCursor)
            self.update()
        if port:
            st = self.states.get(port) or {}
            plan = self.plan.get(port, {})
            tip = f"Port {port:02d} · {plan.get('role', '')} · {sw.link_text(st) if st else 'no reading'}"
            if st.get("error_delta"):
                tip += f"\n+{st['error_delta']:,} BadPkt (Tx+Rx) since the previous reading"
            QToolTip.showText(e.globalPosition().toPoint(), tip, self)

    def leaveEvent(self, _):
        self.hover = None
        self.update()

    def mousePressEvent(self, e):
        port = self._port_at(e.position())
        if port:
            self.selected = port
            self.update()
            self.portClicked.emit(port)

    def keyPressEvent(self, e):
        order = list(hardware.SWITCH["port_order"])
        i = order.index(self.selected) if self.selected in order else 0
        if e.key() in (Qt.Key_Left, Qt.Key_Right):
            i = max(0, min(len(order) - 1, i + (1 if e.key() == Qt.Key_Right else -1)))
            self.selected = order[i]
            self.update()
            self.portClicked.emit(self.selected)
        else:
            super().keyPressEvent(e)


# --- timeline ---------------------------------------------------------------------------

class EvidenceTimeline(QWidget):
    """Lanes per plane; windows show 'changed somewhere between two readings'."""
    LANE_H = 26
    LABEL_W = 104
    AXIS_H = 22

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.events: list[dict] = []
        self.incidents: list[dict] = []
        self.start_ms = 0
        self.end_ms = 1
        self.now_ms = 0
        self._marks: list[tuple[QRectF, dict]] = []
        self.setFixedHeight(self.LANE_H * len(PLANES) + self.AXIS_H + 12)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def sizeHint(self):
        return QSize(800, self.LANE_H * len(PLANES) + self.AXIS_H + 10)

    def set_data(self, events, incidents, start_ms, end_ms, now_ms):
        self.events, self.incidents = events, incidents
        self.start_ms, self.end_ms, self.now_ms = start_ms, max(end_ms, start_ms + 60_000), now_ms
        self.update()

    def _x(self, ms: float, area: QRectF) -> float:
        span = self.end_ms - self.start_ms
        return area.left() + (ms - self.start_ms) / span * area.width()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        area = QRectF(self.LABEL_W, 4, self.width() - self.LABEL_W - 10, self.LANE_H * len(PLANES))
        f = QFont("Segoe UI", 8)
        p.setFont(f)
        for i, (key, name) in enumerate(PLANES):
            y = area.top() + i * self.LANE_H
            if i % 2 == 0:
                p.fillRect(QRectF(0, y, self.width(), self.LANE_H), qc(C["bg1"], 140))
            p.setPen(QColor(C["text2"]))
            p.drawText(QRectF(8, y, self.LABEL_W - 12, self.LANE_H), Qt.AlignVCenter | Qt.AlignLeft, name)
            p.setPen(QPen(qc(C["line"], 200), 1))
            p.drawLine(QPointF(area.left(), y + self.LANE_H / 2), QPointF(area.right(), y + self.LANE_H / 2))
        # incidents as bands
        self._marks = []
        for inc in self.incidents:
            s, e = inc.get("start_ms"), inc.get("end_ms") or self.now_ms
            if s is None or e < self.start_ms or s > self.end_ms:
                continue
            x1, x2 = max(area.left(), self._x(s, area)), min(area.right(), self._x(e, area))
            band = QRectF(x1, area.top(), max(2.0, x2 - x1), area.height())
            p.fillRect(band, qc(C["crit"], 26))
            p.fillRect(QRectF(x1, area.top(), max(2.0, x2 - x1), 2), qc(C["crit"], 200))
            self._marks.append((band, {"title": f"Incident: {inc.get('title', '')}", "ts_ms": s, "end": inc.get("end_ms"),
                                       "incident": True, "status": inc.get("status")}))
        lane = {k: i for i, (k, _) in enumerate(PLANES)}
        for ev in self.events:
            i = lane.get(ev.get("plane"), lane["management"])
            y = area.top() + i * self.LANE_H + self.LANE_H / 2
            color = QColor(SEV.get(ev.get("severity"), C["text3"]))
            t1 = ev["ts_ms"]
            t0 = ev.get("start_ms")
            if t1 < self.start_ms or (t0 or t1) > self.end_ms:
                if t0 is not None and t0 < self.end_ms and t1 > self.start_ms:
                    pass                                  # window overlaps the range: draw clipped
                else:
                    before = t1 < self.start_ms
                    x = area.left() + 5 if before else area.right() - 5
                    tri = QPainterPath()
                    d = -1 if before else 1
                    tri.moveTo(x + 5 * d, y)
                    tri.lineTo(x - 2 * d, y - 5)
                    tri.lineTo(x - 2 * d, y + 5)
                    tri.closeSubpath()
                    p.setPen(Qt.NoPen)
                    p.setBrush(qc(color.name(), 200))
                    p.drawPath(tri)
                    self._marks.append((QRectF(x - 7, y - 7, 14, 14), dict(ev, outside=True)))
                    continue
            if ev.get("kind") == "snapshot":
                x = self._x(t1, area)
                p.setPen(QPen(qc(C["eth"], 200), 1.5))
                p.drawLine(QPointF(x, y - 7), QPointF(x, y + 7))
                self._marks.append((QRectF(x - 4, y - 8, 8, 16), ev))
                continue
            if t0 is not None and t0 != t1:
                x0, x1 = max(area.left(), self._x(t0, area)), min(area.right(), self._x(t1, area))
                bar = QRectF(x0, y - 4, max(3.0, x1 - x0), 8)
                p.setPen(QPen(qc(color.name(), 210), 1))
                p.setBrush(qc(color.name(), 70))
                p.drawRoundedRect(bar, 3, 3)
                self._marks.append((bar.adjusted(-2, -4, 2, 4), ev))
            else:
                x = self._x(t1, area)
                r = 4.5
                p.setPen(QPen(QColor(C["bg1"]), 1.5))
                p.setBrush(color)
                if ev.get("derived") or ev.get("router_clock"):
                    p.setBrush(Qt.NoBrush)
                    p.setPen(QPen(color, 1.6))
                p.drawEllipse(QPointF(x, y), r, r)
                self._marks.append((QRectF(x - 6, y - 7, 12, 14), ev))
        # axis
        ay = area.bottom() + 4
        p.setPen(QPen(QColor(C["line2"]), 1))
        p.drawLine(QPointF(area.left(), ay), QPointF(area.right(), ay))
        span = self.end_ms - self.start_ms
        steps = [60_000, 300_000, 900_000, 1_800_000, 3_600_000, 10_800_000, 21_600_000, 43_200_000,
                 86_400_000, 172_800_000, 604_800_000, 2_592_000_000]
        target = max(2, int(area.width() // 110))
        step = next((s for s in steps if span / s <= target), steps[-1])
        local0 = dt.datetime.fromtimestamp(self.start_ms / 1000, SITE_TZ)
        offset = int(local0.utcoffset().total_seconds() * 1000)
        first = ((self.start_ms + offset) // step + 1) * step - offset
        fmt = "%d %b" if step >= 86_400_000 else ("%H:%M" if span <= 20 * 3_600_000 else "%d.%m %H:%M")
        p.setPen(QColor(C["text3"]))
        t = first
        while t < self.end_ms:
            x = self._x(t, area)
            p.drawLine(QPointF(x, ay), QPointF(x, ay + 3))
            p.drawText(QRectF(x - 40, ay + 3, 80, 14), Qt.AlignCenter,
                       dt.datetime.fromtimestamp(t / 1000, SITE_TZ).strftime(fmt))
            t += step
        if not self.events and not self.incidents:
            p.setPen(QColor(C["text3"]))
            p.setFont(QFont("Segoe UI", 9))
            p.drawText(area, Qt.AlignCenter, "No equipment evidence in this range — import a reading to start the timeline.")
        p.end()

    def mouseMoveEvent(self, e):
        pos = e.position()
        for rect, ev in reversed(self._marks):
            if rect.contains(pos):
                lines = [ev.get("title", "")]
                if ev.get("incident"):
                    lines.append(f"{local_text(ev['ts_ms'])} → {local_text(ev['end']) if ev.get('end') else 'open'}")
                elif ev.get("start_ms") and ev["start_ms"] != ev["ts_ms"]:
                    lines.append(f"Between readings {local_text(ev['start_ms'])} and {local_text(ev['ts_ms'])}")
                else:
                    lines.append(local_text(ev["ts_ms"]))
                if ev.get("detail"):
                    lines.append(str(ev["detail"]))
                if ev.get("outside"):
                    lines.append("Outside the shown range (arrow at the edge)")
                if ev.get("derived"):
                    lines.append("Derived from an operator observation time")
                if ev.get("router_clock"):
                    lines.append("Router clock — not verified")
                if ev.get("source"):
                    lines.append(f"Source: {SOURCES.get(ev['source'], ev['source'])}")
                QToolTip.showText(e.globalPosition().toPoint(), "\n".join(lines), self)
                return
        QToolTip.hideText()


class TimelineCard(Card):
    def __init__(self, title: str):
        super().__init__(title)
        self.mode = "all"
        self.seg = seg_buttons([("all", "All evidence"), ("range", "Selected range")], "all", self._mode)
        self.head.addWidget(self.seg)
        self.timeline = EvidenceTimeline()
        self.box.addWidget(self.timeline)
        items = (("│ reading", C["eth"]), ("● ok / up", C["ok"]), ("● warning", C["warn"]), ("● down / alarm", C["crit"]),
                 ("▬ changed somewhere between two readings", C["text2"]), ("○ derived time or router clock", C["text2"]),
                 ("▮ incident", C["crit"]))
        legend = label("&nbsp;&nbsp;&nbsp;".join(
            f"<span style='color:{c}'>{t[0]}</span>&nbsp;<span style='color:{C['text3']}'>{t[2:]}</span>" for t, c in items),
            "faint", wrap=True)
        legend.setTextFormat(Qt.RichText)
        self.box.addWidget(legend)
        self._args = None

    def _mode(self, key):
        self.mode = key
        if self._args:
            self.render(*self._args)

    def render(self, events, incidents, view):
        self._args = (events, incidents, view)
        now = view.get("now_ms") or utc_ms()
        if self.mode == "range" and view.get("start_ms") is not None:
            start, end = view["start_ms"], view.get("end_ms") or now
        else:
            # extent of observed readings; derived times far in the past (e.g. a boot days ago)
            # are drawn as edge markers instead of squashing the readings
            core = [e for e in events if not e.get("derived")] or events
            times = [e["ts_ms"] for e in core] + [e["start_ms"] for e in core if e.get("start_ms")]
            times += [i["start_ms"] for i in incidents if i.get("start_ms") and times and min(times) <= i["start_ms"] <= max(times)]
            if times:
                start, end = min(times), max(times)
                pad = max(300_000, (end - start) * 0.04)
                start, end = int(start - pad), int(end + pad)
            else:
                start, end = now - 86_400_000, now
        self.timeline.set_data(events, incidents, start, end, now)


# --- base page ------------------------------------------------------------------------

class _EquipmentPage(QWidget):
    kind = ""

    def __init__(self, action: Action):
        super().__init__()
        self.action = action
        self.view: dict = {}
        self._pending: list[dict] = []
        self._fingerprint = None
        self._unconfirmed = False
        self._fit_pending = False
        self.setObjectName("EquipmentPage")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(STYLE)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("EqScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.body = QWidget()
        self.body.setObjectName("EqBody")
        self.col = QVBoxLayout(self.body)
        self.col.setContentsMargins(22, 18, 22, 22)
        self.col.setSpacing(12)
        self.scroll.setWidget(self.body)
        outer.addWidget(self.scroll)
        # hooks so tests and the shell can drive dialogs without modal loops
        self.exec_dialog: Callable[[QDialog], int] = lambda d: d.exec()
        self.confirm: Callable[[str, str], bool] = self._confirm

    def _confirm(self, title: str, text: str) -> bool:
        box = QMessageBox(QMessageBox.Question, title, text, QMessageBox.Yes | QMessageBox.No, self)
        box.setDefaultButton(QMessageBox.No)
        box.setStyleSheet(STYLE + f"QMessageBox {{ background: {C['bg2']}; }}")
        return box.exec() == QMessageBox.Yes

    def header(self, title: str, chip: str, subtitle: str, buttons: list[QWidget]) -> None:
        row = QBoxLayout(QBoxLayout.LeftToRight)
        row.setSpacing(8)
        self.header_row = row
        left = QVBoxLayout()
        left.setSpacing(2)
        t = QHBoxLayout()
        t.setSpacing(10)
        t.addWidget(label(title, "title"))
        t.addWidget(pill(chip, C["eth"]), 0, Qt.AlignVCenter)
        t.addStretch(1)
        left.addLayout(t)
        self.subtitle = label(subtitle, "muted", wrap=True)
        left.addWidget(self.subtitle)
        row.addLayout(left, 1)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        for b in buttons:
            bar.addWidget(b, 0, Qt.AlignTop)
        self.header_bar = bar
        row.addLayout(bar, 0)
        self.col.addLayout(row)
        self.status = label("", "faint", wrap=True)
        self.col.addWidget(self.status)

    def records(self) -> list[dict]:
        live = list(self.view.get(self.kind) or [])
        keys = {((r.get("data") or {}).get("observed_ms"), (r.get("data") or {}).get("entered_ms")) for r in live}
        now = utc_ms()
        keep = []
        for rec in self._pending:
            k = (rec["data"]["observed_ms"], rec["data"]["entered_ms"])
            if k in keys:
                continue
            if now - rec["pending_since"] > PENDING_TIMEOUT_MS:
                self._unconfirmed = True
                continue
            keep.append(rec)
        self._pending = keep
        return keep + live

    def save(self, data: dict) -> None:
        self.action("record", {"kind": self.kind, "ts_ms": int(data["observed_ms"]), "data": data})
        self._pending.append({"id": f"pending-{data['entered_ms']}-{len(self._pending)}", "kind": self.kind,
                              "ts_ms": data["observed_ms"], "data": data, "pending_since": utc_ms()})
        self._fingerprint = None
        self.render()
        self._schedule_fit()

    def fit_body(self) -> None:
        """Give the scroll body the height its word-wrapped content needs at the current width.

        QScrollArea sizes its widget from minimumSizeHint, which ignores height-for-width,
        so wrapped labels would otherwise be squeezed on top of each other.
        """
        w = self.scroll.viewport().width()
        if w <= 0:
            return
        need = self.col.totalHeightForWidth(w) if self.col.hasHeightForWidth() else self.col.sizeHint().height()
        need = max(need, self.col.totalMinimumSize().height())
        if self.body.minimumHeight() != need:
            self.body.setMinimumHeight(need)

    def _schedule_fit(self) -> None:
        if not self._fit_pending:
            self._fit_pending = True
            QTimer.singleShot(0, self._run_fit)

    def _run_fit(self) -> None:
        self._fit_pending = False
        self.fit_body()

    def showEvent(self, e):
        super().showEvent(e)
        self._schedule_fit()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        row = getattr(self, "header_row", None)
        if row is not None:
            narrow = self.width() < 900          # buttons go under the title instead of forcing width
            row.setDirection(QBoxLayout.TopToBottom if narrow else QBoxLayout.LeftToRight)
            bar = self.header_bar
            if narrow and bar.itemAt(bar.count() - 1).spacerItem() is None:
                bar.addStretch(1)
            elif not narrow and bar.count() and bar.itemAt(bar.count() - 1).spacerItem() is not None:
                bar.takeAt(bar.count() - 1)
        self._schedule_fit()

    def lang(self) -> str:
        return (self.view.get("settings") or {}).get("language", "en")

    def refresh(self, view: dict) -> None:
        self.view = view or {}
        recs = self.records()
        fp = (tuple((r.get("id"), r.get("ts_ms")) for r in recs[:500]),
              tuple((r.get("id"), r.get("ts_ms")) for r in (self.view.get("switch" if self.kind == "router" else "router") or [])[:500]),
              tuple((i.get("id"), i.get("start_ms"), i.get("end_ms"), i.get("status")) for i in (self.view.get("incidents") or [])[:200]),
              self.view.get("start_ms"), self.view.get("end_ms"), repr((self.view.get("settings") or {}).get("switch_plan")),
              repr((self.view.get("settings") or {}).get("confirmed_links")))
        if fp != self._fingerprint:
            self._fingerprint = fp
            self.render()
        else:
            self.tick()
        self._schedule_fit()

    def render(self) -> None:  # pragma: no cover - overridden
        pass

    def tick(self) -> None:
        pass

    def open_guide(self, guides: list[dict]) -> None:
        dlg = GuideDialog(self, guides, self.lang())
        self.exec_dialog(dlg)


class GuideDialog(QDialog):
    def __init__(self, parent, guides: list[dict], lang: str = "en"):
        super().__init__(parent)
        self.setObjectName("EquipmentDialog")
        self.setStyleSheet(STYLE)
        self.setWindowTitle("Operator guide")
        self.resize(720, 620)
        self.guides = guides
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        top = QHBoxLayout()
        top.addWidget(label("Operator guide · read-only", "card"))
        top.addStretch(1)
        self.seg = seg_buttons([("en", "English"), ("bs", "Bosanski")], lang if lang in ("en", "bs") else "en", self.show_lang)
        top.addWidget(self.seg)
        lay.addLayout(top)
        self.text = QTextBrowser()
        self.text.setOpenLinks(False)
        lay.addWidget(self.text, 1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        lay.addWidget(close, 0, Qt.AlignRight)
        self.show_lang(lang if lang in ("en", "bs") else "en")

    def show_lang(self, lang: str) -> None:
        html = "<hr style='border:0;border-top:1px solid #222D3C'>".join(guide.to_html(g, lang) for g in self.guides)
        self.text.setHtml(f"<div style='color:{C['text']};font-family:Segoe UI;font-size:13px'>{html}</div>")


# --- switch inspector --------------------------------------------------------------------

class PortInspector(Card):
    def __init__(self):
        super().__init__("Port inspector")
        self.setMinimumWidth(330)
        head = QHBoxLayout()
        head.setSpacing(10)
        self.num = label("01", "big")
        self.num.setStyleSheet(f"font-size: 30px; font-weight: 600; color: {C['eth']}; font-family: '{MONO}';")
        head.addWidget(self.num)
        names = QVBoxLayout()
        names.setSpacing(0)
        self.role = label("", None)
        self.role.setStyleSheet("font-size: 15px; font-weight: 600;")
        self.peer = label("", "muted", wrap=True)
        names.addWidget(self.role)
        names.addWidget(self.peer)
        head.addLayout(names, 1)
        self.plan_pill = pill("PLANNED", C["warn"])
        self.plan_pill.setToolTip("Port map supplied for this site; not yet verified on site by an operator.")
        head.addWidget(self.plan_pill, 0, Qt.AlignTop)
        self.box.addLayout(head)
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(12)
        self.grid.setVerticalSpacing(5)
        self.box.addLayout(self.grid)
        self.counters = make_table(["Counter", "Value", "Δ since previous"], mono=(1, 2), stretch=0)
        self.counters.setSelectionMode(QAbstractItemView.NoSelection)
        self.box.addWidget(self.counters)
        self.ratios = QGridLayout()
        self.ratios.setHorizontalSpacing(10)
        self.ratios.setVerticalSpacing(3)
        self.box.addLayout(self.ratios)
        self.note = label("", "warn", wrap=True)
        self.box.addWidget(self.note)
        self.box.addWidget(label("BadPkt groups frame size and FCS errors. Some jumbo frames count in both totals "
                                 "(guide p. 43). These fields cannot establish CRC errors or traffic rates.", "faint", wrap=True))
        self.local = label("", "faint", wrap=True)
        self.box.addWidget(self.local)
        self.history_title = label("HISTORY", "card")
        self.box.addWidget(self.history_title)
        self.history = make_table(["Observed", "Link", "TxGood", "TxBad", "RxGood", "RxBad", "ΔBad"], mono=(2, 3, 4, 5, 6), stretch=0)
        for i, tip in enumerate(("Observation time (site time)", "Link Status", "TxGoodPkt", "TxBadPkt", "RxGoodPkt",
                                 "RxBadPkt", "TxBadPkt + RxBadPkt increase since the previous reading")):
            self.history.horizontalHeaderItem(i).setToolTip(tip)
        self.history.horizontalHeader().setMinimumSectionSize(30)
        self.history.setStyleSheet("QTableWidget::item { padding: 0 3px; }")
        self.box.addWidget(self.history)
        self.more = label("", "faint")
        self.box.addWidget(self.more)
        self.box.addStretch(1)
        self._age_label: QLabel | None = None
        self._observed: int | None = None

    def _field(self, row: int, name: str, value: str, color: str | None = None, tip: str = "") -> QLabel:
        self.grid.addWidget(label(name, "faint"), row, 0, Qt.AlignTop)
        v = label(value, None, wrap=True, select=True)
        if color:
            v.setStyleSheet(f"color: {color};")
        if tip:
            v.setToolTip(tip)
        self.grid.addWidget(v, row, 1)
        return v

    def show_port(self, port: int, plan: dict, latest: dict | None, history: list[dict], view: dict) -> None:
        clear_layout(self.grid)
        clear_layout(self.ratios)
        now = view.get("now_ms") or utc_ms()
        self.num.setText(f"{port:02d}")
        self.role.setText(plan.get("role") or "Port")
        length = plan.get("length_m")
        bits = [plan.get("peer") or "No device planned"]
        if length or plan.get("cable"):
            bits.append(" ".join(x for x in ((f"{length:g} m" if length else ""), plan.get("cable") or "") if x))
        self.peer.setText(" · ".join(bits))
        status = plan.get("status", "planned")
        set_pill(self.plan_pill, status.upper(), C["warn"] if status == "planned" else C["ok"])
        self.plan_pill.setToolTip("Port map supplied for this site; not yet verified on site by an operator."
                                  if status == "planned" else
                                  "Cabling confirmed on site by the operator (Settings › confirmed links).")
        reading = latest["reading"] if latest else None
        rec = latest["record"] if latest else None
        row = 0
        if not reading:
            self._field(row, "Evidence", "No reading for this port yet. Import a Port Statistics reading.", C["text2"])
            self._age_label = None
            self._observed = None
            self.counters.setVisible(False)
            fill_table(self.history, [], max_rows=1)
            self.history.setVisible(False)
            self.history_title.setVisible(False)
            self.note.setText("")
            self.more.setText("")
        else:
            d = rec["data"]
            self.counters.setVisible(True)
            self.history.setVisible(True)
            self.history_title.setVisible(True)
            admin = {"enabled": "Enabled", "disabled": "Disabled"}.get(reading.get("admin"), "Not shown")
            self._field(row, "Admin", admin, C["text"] if reading.get("admin") == "enabled" else C["text3"],
                        "Status column of Port Statistics (Enable/Disable)"); row += 1
            link = reading.get("link")
            self._field(row, "Oper (link)", {"up": "Up", "down": "Down"}.get(link, "Unknown"),
                        C["ok"] if link == "up" else C["text2"], "Link Status column"); row += 1
            self._field(row, "Speed / duplex",
                        f"{reading['speed_mbps']} Mbps / {(reading.get('duplex') or '?')}" if reading.get("speed_mbps") else
                        ("—" if link != "up" else "Not shown"), None, f"Raw: {reading.get('link_raw') or '—'}"); row += 1
            self._observed = d["observed_ms"]
            self._age_label = self._field(row, "Observed", "", None,
                                          "Observation time entered by the operator (Europe/Sarajevo)"); row += 1
            src = SOURCES.get(d.get("source"), d.get("source"))
            if d.get("edited"):
                src += " · corrected in preview"
            if str(rec.get("id", "")).startswith("pending-"):
                src += " · saving…"
            self._field(row, "Source", src, C["text2"]); row += 1
            if d.get("event"):
                self._field(row, "Recorded action", sw.EVENTS[d["event"]], C["warn"]); row += 1
            self.tick(view)
            # counters
            cmp_row = next((h["compare"] for h in history if h["reading"] is reading), None)
            rows, colors = [], []
            for k in sw.COUNTERS:
                val = reading.get(k)
                delta_txt, col = "—", C["text3"]
                if cmp_row:
                    c = cmp_row["counters"][k]
                    if c["status"] == "ok":
                        delta_txt = f"+{c['delta']:,}"
                        col = C["warn"] if k.endswith("bad") and c["delta"] else C["text"]
                    elif c["status"] == "reset":
                        delta_txt, col = f"reset · {c['since_reset']:,} since", C["warn"]
                    elif c["status"] == "decreased":
                        delta_txt, col = "decreased", C["warn"]
                    else:
                        delta_txt = "missing"
                rows.append([sw.LABELS[k], fmt_int(val), delta_txt])
                colors.append([C["text2"], C["warn"] if k.endswith("bad") and val else C["text"], col])
            fill_table(self.counters, rows, colors, max_rows=4)
            self.counters.setToolTip("Exact values as read; Δ is only shown when both readings are known "
                                     "and no reset was recorded in between.")
            r = 0
            if cmp_row:
                for name, pair in (("Tx bad share, interval", cmp_row["tx"]), ("Rx bad share, interval", cmp_row["rx"])):
                    self.ratios.addWidget(label(name, "faint"), r, 0)
                    v = label(fmt_ratio(*pair), None, select=True)
                    v.setStyleSheet(f"font-family: '{MONO}'; font-size: 12px;")
                    self.ratios.addWidget(v, r, 1)
                    r += 1
            for name, bad, good in (("Tx bad share, counter total", reading.get("tx_bad"), reading.get("tx_good")),
                                    ("Rx bad share, counter total", reading.get("rx_bad"), reading.get("rx_good"))):
                self.ratios.addWidget(label(name, "faint"), r, 0)
                v = label(fmt_ratio(bad, good), None, select=True)
                v.setStyleSheet(f"font-family: '{MONO}'; font-size: 12px; color: {C['text2']};")
                v.setToolTip("Since the counters last started (Clear or switch power-up); the start time is unknown unless recorded.")
                self.ratios.addWidget(v, r, 1)
                r += 1
            notes = []
            if cmp_row and cmp_row.get("discontinuity"):
                notes.append({"operator_clear": "Clear recorded before this reading: the Δ column cannot be exact.",
                              "operator_reboot": "Reboot recorded before this reading: the Δ column cannot be exact.",
                              "all_decreased": "All counters went down since the previous reading: Clear or reboot (not distinguishable).",
                              "partial_decrease": "A counter went down: rollover, reset or entry error (counter width undocumented)."}
                             [cmp_row["discontinuity"]])
            if cmp_row and cmp_row["link_changed"]:
                notes.append(f"Link changed {cmp_row['link_a']} → {cmp_row['link_b']} between the two readings.")
            if not cmp_row:
                notes.append("Only one reading of this port: take another to see exact changes.")
            self.note.setText(" ".join(notes))
            self.note.setVisible(bool(notes))
            # history
            hrows, hcolors = [], []
            for h in history[:10]:
                rd = h["reading"]
                cr = h["compare"]
                if rd is None:
                    hrows.append([short_time(h["observed_ms"]), "not in reading", "", "", "", "", ""])
                    hcolors.append([None, C["text3"]])
                    continue
                if cr is None:
                    dbad = "first"
                elif cr["error_delta"] is not None:
                    dbad = f"+{cr['error_delta']:,}"
                elif cr["discontinuity"]:
                    dbad = "reset"
                else:
                    dbad = "—"
                hrows.append([short_time(h["observed_ms"]), compact_link(rd), fmt_int(rd.get("tx_good")), fmt_int(rd.get("tx_bad")),
                              fmt_int(rd.get("rx_good")), fmt_int(rd.get("rx_bad")), dbad])
                hcolors.append([C["text2"], C["ok"] if rd.get("link") == "up" else C["text2"], None,
                                C["warn"] if rd.get("tx_bad") else None, None, C["warn"] if rd.get("rx_bad") else None,
                                C["warn"] if cr and cr["error_delta"] else (C["warn"] if dbad == "reset" else C["text3"])])
            fill_table(self.history, hrows, hcolors, max_rows=10)
            self.more.setText(f"+{len(history) - 10} older readings" if len(history) > 10 else "")
            self.more.setVisible(bool(self.more.text()))
        # port 03 local context: VERA's own Ethernet adapter (independent Windows evidence)
        if plan.get("role") == "Monitoring":
            eth = (view.get("paths") or {}).get("Ethernet") or {}
            if eth:
                state = "up" if eth.get("up") else "down"
                speed = f", {eth['speed_mbps']:g} Mbps" if eth.get("speed_mbps") else ""
                self.local.setText(f"This PC's Ethernet adapter (Windows): {state}{speed}. That the adapter reaches "
                                   "port 03 through the Surface dock is the plan, not verified.")
            else:
                self.local.setText("This PC's Ethernet adapter state is not in the current view.")
        else:
            self.local.setText("")

    def tick(self, view: dict) -> None:
        if self._age_label is None or self._observed is None:
            return
        now = view.get("now_ms") or utc_ms()
        text = f"{local_text(self._observed)} · {age_text(now - self._observed, precise=False)} ago"
        start = view.get("start_ms")
        if start is not None and self._observed < start:
            text += " · older than the selected range"
        self._age_label.setText(text)


# --- switch import dialogs ---------------------------------------------------------------

LINK_CHOICES = ["—", "Link Down", "10M Half", "10M Full", "100M Half", "100M Full", "1000M Full", "Link Up (speed not shown)"]


class _ObservedRow(QWidget):
    def __init__(self, initial_ms: int | None = None):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addWidget(label("Observed at", "faint"))
        self.edit = QDateTimeEdit(ms_to_qdatetime(initial_ms) if initial_ms else site_now_qdatetime())
        self.edit.setDisplayFormat("dd.MM.yyyy  HH:mm:ss")
        self.edit.setCalendarPopup(True)
        self.edit.setToolTip("Site time (Europe/Sarajevo) when the vendor page was read")
        lay.addWidget(self.edit)
        now = QPushButton("Now")
        now.setProperty("seg", True)
        now.clicked.connect(lambda: self.edit.setDateTime(site_now_qdatetime()))
        lay.addWidget(now)
        lay.addWidget(label("Europe/Sarajevo", "faint"))
        lay.addStretch(1)

    def ms(self) -> int:
        return qdatetime_to_ms(self.edit.dateTime())

    def set_ms(self, ms: int) -> None:
        self.edit.setDateTime(ms_to_qdatetime(ms))


class SwitchImportDialog(QDialog):
    """Paste / CSV / screenshot OCR / manual entry → editable review grid → save."""

    def __init__(self, page: "SwitchPage", mode: str):
        super().__init__(page)
        self.page = page
        self.mode = mode
        self.source = {"paste": "paste", "manual": "manual", "csv": "csv", "ocr": "ocr"}[mode]
        self.multi: list[sw.ParseResult] = []
        self._filling = False
        self.edited = False
        self.saved: list[dict] = []
        self._relay = _Relay()
        self._relay.done.connect(self._ocr_done)
        self.setObjectName("EquipmentDialog")
        self.setStyleSheet(STYLE)
        self.setWindowTitle("Switch reading · TL-SG105E")
        self.resize(820, 700)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        titles = {"paste": "Paste Port Statistics", "manual": "Manual entry", "csv": "Import CSV",
                  "ocr": "Screenshot · local OCR"}
        lay.addWidget(label(titles[mode], "title"))
        lay.addWidget(label({
            "paste": "Copy the table from Monitoring > Port Statistics on the switch page and paste it below. Check every value before saving.",
            "manual": "Type the values exactly as shown on Monitoring > Port Statistics. Leave a cell empty if it is not visible.",
            "csv": "Choose a CSV with a header row: Port, Status, Link Status, TxGoodPkt, TxBadPkt, RxGoodPkt, RxBadPkt and optionally Observed, Event.",
            "ocr": "Windows' built-in OCR reads a screenshot on this PC. Nothing is downloaded or uploaded and the image is not stored. "
                   "OCR often misses single digits — compare every cell with the switch page.",
        }[mode], "muted", wrap=True))
        self.text = None
        if mode in ("paste", "ocr"):
            if mode == "ocr":
                row = QHBoxLayout()
                self.pick = QPushButton("Choose screenshot…")
                self.pick.clicked.connect(self.choose_image)
                row.addWidget(self.pick)
                self.ocr_status = label("No screenshot chosen.", "faint", wrap=True)
                row.addWidget(self.ocr_status, 1)
                lay.addLayout(row)
            self.text = QPlainTextEdit()
            self.text.setPlaceholderText("port 1\tEnable\t1000M Full\t…\nport 2\tEnable\tLink Down\t0\t0\t0\t0\n…")
            self.text.setFixedHeight(130)
            self.text.setFont(QFont(MONO, 9))
            self._debounce = QTimer(self)
            self._debounce.setSingleShot(True)
            self._debounce.setInterval(250)
            self._debounce.timeout.connect(self.parse_text)
            self.text.textChanged.connect(self._debounce.start)
            lay.addWidget(self.text)
        if mode == "csv":
            row = QHBoxLayout()
            b = QPushButton("Choose CSV file…")
            b.clicked.connect(self.choose_csv)
            row.addWidget(b)
            self.csv_status = label("No file chosen.", "faint", wrap=True)
            row.addWidget(self.csv_status, 1)
            lay.addLayout(row)
        lay.addWidget(label("REVIEW · EXACT VALUES AS SHOWN ON THE SWITCH", "card"))
        self.grid = QTableWidget(5, 7)
        self.grid.setHorizontalHeaderLabels(["Port", "Status", "Link Status", "TxGoodPkt", "TxBadPkt", "RxGoodPkt", "RxBadPkt"])
        self.grid.verticalHeader().setVisible(False)
        self.grid.verticalHeader().setDefaultSectionSize(30)
        self.grid.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.grid.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.grid.setFixedHeight(30 * 5 + 34)
        mono = QFont(MONO, 9)
        for r in range(5):
            it = QTableWidgetItem(f"port {r + 1}")
            it.setFlags(Qt.ItemIsEnabled)
            self.grid.setItem(r, 0, it)
            st = QComboBox()
            st.addItems(["—", "Enable", "Disable"])
            st.currentIndexChanged.connect(self._mark_edited)
            self.grid.setCellWidget(r, 1, st)
            ln = QComboBox()
            ln.addItems(LINK_CHOICES)
            ln.currentIndexChanged.connect(self._mark_edited)
            self.grid.setCellWidget(r, 2, ln)
            for c in range(3, 7):
                cell = QTableWidgetItem("")
                cell.setFont(mono)
                cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.grid.setItem(r, c, cell)
        self.grid.itemChanged.connect(self._mark_edited)
        lay.addWidget(self.grid)
        self.multi_label = label("", "muted", wrap=True)
        lay.addWidget(self.multi_label)
        meta = QGridLayout()
        meta.setHorizontalSpacing(10)
        meta.setVerticalSpacing(8)
        self.observed = _ObservedRow()
        meta.addWidget(self.observed, 0, 0, 1, 2)
        meta.addWidget(label("Before this reading", "faint"), 1, 0)
        self.event = QComboBox()
        for key in (None, "clear", "reboot"):
            self.event.addItem(sw.EVENTS[key], key)
        self.event.setToolTip("Record a Clear or switch reboot so that falling counters are explained, not guessed.")
        meta.addWidget(self.event, 1, 1)
        meta.addWidget(label("Note", "faint"), 2, 0)
        self.note = QLineEdit()
        self.note.setMaxLength(240)
        self.note.setPlaceholderText("Optional. Addresses, MACs and passwords are removed automatically.")
        meta.addWidget(self.note, 2, 1)
        meta.setColumnStretch(1, 1)
        lay.addLayout(meta)
        self.warn = label("", "warn", wrap=True)
        lay.addWidget(self.warn)
        lay.addStretch(1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.save_btn = QPushButton("Save reading")
        self.save_btn.setProperty("primary", True)
        self.save_btn.clicked.connect(self.save)
        buttons.addWidget(cancel)
        buttons.addWidget(self.save_btn)
        lay.addLayout(buttons)

    def _mark_edited(self, *_):
        if not self._filling:
            self.edited = self.mode != "manual"

    # --- filling
    def fill(self, readings: list[sw.PortReading]) -> None:
        self._filling = True
        by = {r.port: r for r in readings}
        for row in range(5):
            r = by.get(row + 1)
            st: QComboBox = self.grid.cellWidget(row, 1)
            ln: QComboBox = self.grid.cellWidget(row, 2)
            st.setCurrentIndex({"enabled": 1, "disabled": 2}.get(r.admin if r else None, 0))
            if r is None or r.link is None:
                ln.setCurrentIndex(0)
            elif r.link == "down":
                ln.setCurrentIndex(1)
            elif r.speed_mbps:
                text = f"{r.speed_mbps}M {(r.duplex or 'full').capitalize()}"
                ln.setCurrentIndex(LINK_CHOICES.index(text) if text in LINK_CHOICES else 7)
            else:
                ln.setCurrentIndex(7)
            for c, k in enumerate(sw.COUNTERS, start=3):
                v = getattr(r, k) if r else None
                self.grid.item(row, c).setText("" if v is None else str(v))
                self.grid.item(row, c).setBackground(QColor(0, 0, 0, 0))
        self._filling = False
        self.edited = False

    def parse_text(self) -> None:
        res = sw.parse_table(self.text.toPlainText(), ocr=self.mode == "ocr")
        self.fill(res.readings)
        self.warn.setText(" ".join(res.warnings[:6]))

    def choose_csv(self, path: str | None = None) -> None:
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Choose CSV", str(Path.home()), "CSV files (*.csv *.txt)")
        if not path:
            return
        self.load_csv(path)

    def load_csv(self, path: str) -> None:
        try:
            if Path(path).stat().st_size > 1_000_000:
                raise ValueError("The file is larger than 1 MB.")
            text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
            results, warnings = sw.parse_csv(text)
        except (OSError, ValueError) as exc:
            self.csv_status.setText(f"Could not read the file: {exc}")
            return
        self.csv_status.setText(f"{Path(path).name} · {len(results)} snapshot(s)")
        self.multi = [r for r in results if r.readings]
        timed = [r for r in self.multi if r.observed_ms is not None]
        if len(self.multi) == 1 and not timed:
            self.fill(self.multi[0].readings)
            self.multi_label.setText("")
            self.multi = []
            self.grid.setEnabled(True)
        elif self.multi:
            self.fill(self.multi[0].readings)
            self.grid.setEnabled(False)
            lines = [f"{local_text(r.observed_ms) if r.observed_ms else 'time from this dialog'} · {len(r.readings)} port(s)"
                     + (f" · {r.event}" if r.event else "") for r in self.multi[:8]]
            more = f" … and {len(self.multi) - 8} more" if len(self.multi) > 8 else ""
            self.multi_label.setText(f"{len(self.multi)} snapshots will be saved with the times in the file "
                                     f"(first shown above, read-only): " + "; ".join(lines) + more)
        self.warn.setText(" ".join(warnings[:6]))

    def choose_image(self, path: str | None = None) -> None:
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Choose screenshot", str(Path.home()),
                                                  "Images (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff)")
        if not path:
            return
        if not self.page.confirm("Run local OCR?",
                                 "Run Windows' built-in OCR on this screenshot?\n\nIt runs only on this PC: nothing is "
                                 "downloaded or uploaded, the image is not copied or stored, and you review every value "
                                 "before saving."):
            self.ocr_status.setText("OCR cancelled.")
            return
        self.ocr_status.setText("Reading screenshot with Windows OCR…")
        self.pick.setEnabled(False)
        relay = self._relay

        def work():
            try:
                relay.done.emit(ocr.recognise(path), "")
            except ValueError as exc:
                relay.done.emit("", str(exc))
        threading.Thread(target=work, daemon=True).start()

    def _ocr_done(self, text: str, error: str) -> None:
        self.pick.setEnabled(True)
        if error:
            self.ocr_status.setText(error)
            return
        self.ocr_status.setText("Text recognised — check it against the screenshot and correct the grid.")
        self.text.setPlainText(text)
        self.parse_text()

    # --- saving
    def readings(self) -> tuple[list[dict], list[str]]:
        out, errors = [], []
        for row in range(5):
            st = self.grid.cellWidget(row, 1).currentIndex()
            ln = self.grid.cellWidget(row, 2).currentText()
            values = {}
            for c, k in enumerate(sw.COUNTERS, start=3):
                raw = self.grid.item(row, c).text().strip()
                item = self.grid.item(row, c)
                if raw and sw.parse_count(raw) is None:
                    errors.append(f"Port {row + 1} {sw.LABELS[k]}: '{raw}' is not an exact non-negative integer.")
                    item.setBackground(qc(C["crit"], 60))
                    values[k] = None
                else:
                    item.setBackground(QColor(0, 0, 0, 0))
                    values[k] = sw.parse_count(raw) if raw else None
            if st == 0 and ln == "—" and all(v is None for v in values.values()):
                continue
            link, speed, duplex = (None, None, None) if ln == "—" else \
                ("up", None, None) if ln.startswith("Link Up") else sw.parse_link(ln)
            out.append({"port": row + 1, "admin": {1: "enabled", 2: "disabled"}.get(st), "link": link,
                        "speed_mbps": speed, "duplex": duplex, "link_raw": None if ln == "—" else ln.split(" (")[0], **values})
        return out, errors

    def save(self) -> None:
        records = list(self.page.records())
        now = utc_ms()
        built = []
        try:
            if self.multi:
                fallback = self.observed.ms()
                for res in sorted(self.multi, key=lambda r: r.observed_ms or fallback):
                    t = res.observed_ms or fallback
                    if t > now + 300_000:
                        raise ValueError(f"A snapshot time ({local_text(t)}) is in the future.")
                    prev = sw.previous_snapshot(records + [{"id": None, "ts_ms": b["observed_ms"], "data": b} for b in built], t)
                    built.append(sw.build_record(res.readings, t, "csv", event=res.event, note=self.note.text(),
                                                 previous=prev["data"] if prev else None,
                                                 previous_id=prev.get("id") if prev else None))
            else:
                readings, errors = self.readings()
                if errors:
                    raise ValueError(" ".join(errors[:4]))
                if not readings:
                    raise ValueError("Nothing to save: fill at least one port.")
                t = self.observed.ms()
                if t > now + 300_000:
                    raise ValueError("The observation time is in the future.")
                prev = sw.previous_snapshot(records, t)
                built.append(sw.build_record(readings, t, self.source, event=self.event.currentData(),
                                             note=self.note.text(), previous=prev["data"] if prev else None,
                                             previous_id=prev.get("id") if prev else None, edited=self.edited))
        except ValueError as exc:
            self.warn.setText(str(exc))
            return
        for data in built:
            self.page.save(data)
        self.saved = built
        self.accept()


class CableTestDialog(QDialog):
    def __init__(self, page: "SwitchPage"):
        super().__init__(page)
        self.page = page
        self.results: list[dict] = []
        self.setObjectName("EquipmentDialog")
        self.setStyleSheet(STYLE)
        self.setWindowTitle("Cable test guide · maintenance only")
        self.resize(760, 720)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        lay.addWidget(label("Cable test guide", "title"))
        lay.addWidget(label("VERA does not run the test. Follow these steps on the switch's own page during a maintenance "
                            "window, then record the result here.", "muted", wrap=True))
        info = QTextBrowser()
        info.setHtml(f"<div style='color:{C['text']};font-family:Segoe UI;font-size:13px'>{guide.to_html(guide.CABLE_TEST, page.lang())}</div>")
        info.setMinimumHeight(250)
        lay.addWidget(info, 1)
        lay.addWidget(label("PASTE THE CABLE TEST ROWS (PORT · TEST RESULT · CABLE FAULT DISTANCE)", "card"))
        self.text = QPlainTextEdit()
        self.text.setFont(QFont(MONO, 9))
        self.text.setPlaceholderText("port 1\tNormal\t25")
        self.text.setFixedHeight(90)
        self.text.textChanged.connect(self.parse)
        lay.addWidget(self.text)
        self.preview = label("", "muted", wrap=True)
        lay.addWidget(self.preview)
        self.observed = _ObservedRow()
        lay.addWidget(self.observed)
        self.confirm_box = QCheckBox("I confirm this test ran during a maintenance window, with staff informed.")
        self.confirm_box.toggled.connect(self._update)
        lay.addWidget(self.confirm_box)
        self.note = QLineEdit()
        self.note.setMaxLength(240)
        self.note.setPlaceholderText("Optional note")
        lay.addWidget(self.note)
        self.warn = label("", "warn", wrap=True)
        lay.addWidget(self.warn)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.save_btn = QPushButton("Record result")
        self.save_btn.setProperty("primary", True)
        self.save_btn.clicked.connect(self.save)
        row.addWidget(cancel)
        row.addWidget(self.save_btn)
        lay.addLayout(row)
        self._update()

    def parse(self) -> None:
        self.results, warnings = sw.parse_cable_test(self.text.toPlainText())
        plan = {p["port"]: p for p in hardware.port_plan((self.page.view.get("settings") or {}))}
        lines = []
        for r in self.results:
            dist = f"{r['distance_m']:g} m" if r["distance_m"] is not None else "—"
            meaning = "cable length" if r["result"] == "normal" else "distance to fault"
            planned = plan.get(r["port"], {}).get("length_m")
            extra = f" (planned cable {planned:g} m)" if planned and r["result"] == "normal" else ""
            lines.append(f"Port {r['port']:02d}: {sw.CABLE_RESULTS[r['result']]} · {meaning} {dist}{extra}")
        self.preview.setText("\n".join(lines) or "")
        self.warn.setText(" ".join(warnings) if self.text.toPlainText().strip() else "")
        self._update()

    def _update(self) -> None:
        self.save_btn.setEnabled(bool(self.results) and self.confirm_box.isChecked())

    def save(self) -> None:
        if not (self.results and self.confirm_box.isChecked()):
            return
        t = self.observed.ms()
        if t > utc_ms() + 300_000:
            self.warn.setText("The observation time is in the future.")
            return
        data = sw.build_record([], t, "paste", event="cable_test", note=self.note.text(), cable_test=self.results)
        self.page.save(data)
        self.accept()


# --- compare + incident correlation ------------------------------------------------------

class CompareCard(Card):
    def __init__(self, page: "SwitchPage"):
        super().__init__("Compare two readings")
        self.page = page
        self.chain: list[dict] = []
        self.swap_btn = QPushButton("Swap")
        self.swap_btn.setProperty("seg", True)
        self.head.addWidget(self.swap_btn)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(label("A", "faint"))
        self.a = QComboBox()
        self.a.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.a.setMinimumContentsLength(14)
        row.addWidget(self.a, 1)
        row.addWidget(label("→  B", "faint"))
        self.b = QComboBox()
        self.b.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.b.setMinimumContentsLength(14)
        row.addWidget(self.b, 1)
        self.box.addLayout(row)
        self.summary = label("", "muted", wrap=True)
        self.box.addWidget(self.summary)
        self.table = make_table(["Port", "Link A → B", "ΔTxGoodPkt", "ΔTxBadPkt", "ΔRxGoodPkt", "ΔRxBadPkt",
                                 "Tx bad share", "Rx bad share", "Notes"], mono=(2, 3, 4, 5, 6, 7), stretch=8)
        self.table._hscroll = True          # wide table: keep room for a horizontal scrollbar
        self.box.addWidget(self.table)
        self.incidents = label("", None, wrap=True, select=True)
        self.box.addWidget(self.incidents)
        self.a.currentIndexChanged.connect(self.update_compare)
        self.b.currentIndexChanged.connect(self.update_compare)
        self.swap_btn.clicked.connect(self.swap)
        self.snaps: list[dict] = []
        self._busy = False

    def set_snapshots(self, snaps: list[dict], chain: list[dict]) -> None:
        self.chain = chain
        keep_a, keep_b = self.a.currentData(), self.b.currentData()
        self._busy = True
        self.snaps = list(reversed(snaps))  # newest first
        for combo in (self.a, self.b):
            combo.clear()
            for rec in self.snaps:
                combo.addItem(sw.snapshot_label(rec), rec.get("id"))
        ids = [r.get("id") for r in self.snaps]
        self.b.setCurrentIndex(ids.index(keep_b) if keep_b in ids else 0)
        self.a.setCurrentIndex(ids.index(keep_a) if keep_a in ids else min(1, len(ids) - 1))
        self._busy = False
        self.update_compare()

    def select(self, a_id, b_id) -> None:
        ids = [r.get("id") for r in self.snaps]
        self._busy = True
        if a_id in ids:
            self.a.setCurrentIndex(ids.index(a_id))
        if b_id in ids:
            self.b.setCurrentIndex(ids.index(b_id))
        self._busy = False
        self.update_compare()

    def swap(self) -> None:
        ia, ib = self.a.currentIndex(), self.b.currentIndex()
        self._busy = True
        self.a.setCurrentIndex(ib)
        self.b.setCurrentIndex(ia)
        self._busy = False
        self.update_compare()

    def update_compare(self) -> None:
        if self._busy:
            return
        view = self.page.view
        self.a.setEnabled(len(self.snaps) >= 2)
        self.b.setEnabled(len(self.snaps) >= 2)
        self.swap_btn.setEnabled(len(self.snaps) >= 2)
        if len(self.snaps) < 2:
            self.summary.setText("Two port readings are needed to compare. "
                                 + ("One reading so far." if self.snaps else "No readings yet."))
            fill_table(self.table, [], max_rows=1)
            self.table.setVisible(False)
            self.incidents.setText("")
            return
        self.table.setVisible(True)
        ra, rb = self.snaps[self.a.currentIndex()], self.snaps[self.b.currentIndex()]
        if ra is rb:
            self.summary.setText("A and B are the same reading.")
            fill_table(self.table, [], max_rows=1)
            self.incidents.setText("")
            return
        da, db = ra["data"], rb["data"]
        if da["observed_ms"] > db["observed_ms"]:
            ra, rb, da, db = rb, ra, db, da
        between = [r["data"] for r in self.chain if da["observed_ms"] < r["data"].get("observed_ms", 0) < db["observed_ms"]
                   and not sw.is_snapshot(r["data"])]
        between += [r["data"] for r in self.chain if da["observed_ms"] < r["data"].get("observed_ms", 0) < db["observed_ms"]
                    and sw.is_snapshot(r["data"]) and r["data"].get("event") in ("clear", "reboot")]
        cmp = sw.compare(da, db, between)
        n_between = sum(1 for r in self.chain if da["observed_ms"] < r["data"].get("observed_ms", 0) < db["observed_ms"]
                        and sw.is_snapshot(r["data"]))
        text = (f"Interval {age_text(cmp['elapsed_ms'])} ({local_text(da['observed_ms'])} → {local_text(db['observed_ms'])}) · "
                f"sources {SOURCES.get(da.get('source'), '?').split(' (')[0].lower()} → {SOURCES.get(db.get('source'), '?').split(' (')[0].lower()}")
        if n_between:
            text += f" · {n_between} reading(s) in between"
        self.summary.setText(text + (f"\n⚠ {cmp['discontinuity_text']}" if cmp["discontinuity"] else
                                     "\nNo counter discontinuity: deltas are exact."))
        self.summary.setStyleSheet(f"color: {C['warn'] if cmp['discontinuity'] else C['text2']};")
        plan = {p["port"]: p for p in hardware.port_plan(view.get("settings"))}
        rows, colors = [], []
        for row in cmp["ports"]:
            cells = [f"{row['port']:02d} {plan.get(row['port'], {}).get('role', '')}",
                     f"{sw.link_text(row['a']) if row['a'] else '—'} → {sw.link_text(row['b']) if row['b'] else '—'}"]
            cols = [None, C["warn"] if row["link_changed"] else C["text2"]]
            for k in sw.COUNTERS:
                c = row["counters"][k]
                if c["status"] == "ok":
                    cells.append(f"+{c['delta']:,}")
                    cols.append(C["warn"] if k.endswith("bad") and c["delta"] else None)
                elif c["status"] == "reset":
                    cells.append(f"reset · {c['since_reset']:,}")
                    cols.append(C["warn"])
                elif c["status"] == "decreased":
                    cells.append("decreased")
                    cols.append(C["warn"])
                else:
                    cells.append("missing")
                    cols.append(C["text3"])
            cells += [fmt_ratio(*row["tx"]), fmt_ratio(*row["rx"]), "; ".join(row["notes"]) or ""]
            cols += [C["text2"], C["text2"], C["text2"]]
            rows.append(cells)
            colors.append(cols)
        fill_table(self.table, rows, colors, max_rows=5, tips=[r[-1] for r in rows])
        # incidents overlapping the interval
        hits = []
        for inc in view.get("incidents") or ():
            s, e = inc.get("start_ms"), inc.get("end_ms")
            if s is None:
                continue
            if s <= db["observed_ms"] and (e is None or e >= da["observed_ms"]):
                inside = s >= da["observed_ms"] and (e is not None and e <= db["observed_ms"])
                hits.append(f"• {inc.get('title', 'Incident')} — {local_text(s)} → {local_text(e) if e else 'open'}"
                            f" ({'fully inside' if inside else 'overlaps'} the interval; status {inc.get('status', '?')})")
        if hits:
            self.incidents.setText("Incidents during this interval (counters only show that a change happened somewhere "
                                   "between A and B):\n" + "\n".join(hits[:8]))
            self.incidents.setStyleSheet(f"color: {C['text']};")
        else:
            self.incidents.setText("No recorded incident overlaps this interval.")
            self.incidents.setStyleSheet(f"color: {C['text3']};")
        self.page._schedule_fit()


class CorrelationCard(Card):
    def __init__(self, page: _EquipmentPage):
        super().__init__("Incident correlation")
        self.page = page
        self.combo = QComboBox()
        self.combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo.setMinimumContentsLength(22)
        self.head.addWidget(self.combo)
        self.lines = label("", None, wrap=True, select=True)
        self.box.addWidget(self.lines)
        open_btn = QPushButton("Open incidents")
        open_btn.setProperty("seg", True)
        open_btn.clicked.connect(lambda: self.page.action("navigate", {"page": "incidents"}))
        self.box.addWidget(open_btn, 0, Qt.AlignLeft)
        self.combo.currentIndexChanged.connect(self.update_lines)
        self.incidents: list[dict] = []
        self.analysis = None
        self.router_records: list[dict] = []

    def set_data(self, incidents: list[dict], analysis: dict, router_records: list[dict]) -> None:
        keep = self.combo.currentData()
        self.incidents = [i for i in incidents if i.get("start_ms") is not None][:50]
        self.analysis, self.router_records = analysis, router_records
        self.combo.blockSignals(True)
        self.combo.clear()
        for inc in self.incidents:
            self.combo.addItem(f"{local_text(inc['start_ms'], seconds=False)} · {inc.get('title', 'Incident')[:60]}", inc.get("id"))
        ids = [i.get("id") for i in self.incidents]
        self.combo.setCurrentIndex(ids.index(keep) if keep in ids else (0 if ids else -1))
        self.combo.blockSignals(False)
        self.combo.setEnabled(bool(self.incidents))
        self.update_lines()

    def update_lines(self) -> None:
        if not self.incidents or self.combo.currentIndex() < 0:
            self.lines.setText("No incidents in the current view. When the analysis engine records an incident, "
                               "the readings that bracket it are listed here.")
            self.lines.setStyleSheet(f"color: {C['text3']};")
            return
        inc = self.incidents[self.combo.currentIndex()]
        res = evidence.correlate(inc, self.analysis, self.router_records)
        head = (f"{inc.get('title', 'Incident')} · {local_text(inc['start_ms'])} → "
                f"{local_text(inc['end_ms']) if inc.get('end_ms') else 'open'} · {inc.get('domain', '')} {inc.get('status', '')}")
        self.lines.setText(head + "\n" + "\n".join("• " + l for l in res["lines"]))
        self.lines.setStyleSheet(f"color: {C['text']};")
        self.page._schedule_fit()


class CapabilityCard(Card):
    """Capability table drawn with wrapping labels so long source notes never clip."""
    COLORS = {"operator-read": C["ok"], "maintenance only": C["warn"], "not documented": C["text2"],
              "not verified": C["text2"], "undocumented": C["warn"], "not observed": C["text3"], "not used": C["text3"],
              "not assumed": C["text3"]}

    def __init__(self, title: str, caps=(), facts=(), source_keys=("S1", "S2", "S3"), note: str = ""):
        super().__init__(title)
        if caps:
            grid = QGridLayout()
            grid.setHorizontalSpacing(12)
            grid.setVerticalSpacing(6)
            for r, (name, status, basis) in enumerate(caps):
                grid.addWidget(label(name, None, wrap=True), r, 0, Qt.AlignTop)
                grid.addWidget(pill(status, self.COLORS.get(status, C["text3"])), r, 1, Qt.AlignTop | Qt.AlignLeft)
                grid.addWidget(label(basis, "faint", wrap=True), r, 2, Qt.AlignTop)
            grid.setColumnStretch(0, 3)
            grid.setColumnStretch(2, 4)
            self.box.addLayout(grid)
        if facts:
            grid = QGridLayout()
            grid.setHorizontalSpacing(12)
            grid.setVerticalSpacing(5)
            for r, (name, value, src) in enumerate(facts):
                grid.addWidget(label(name, "faint", wrap=True), r, 0, Qt.AlignTop)
                grid.addWidget(label(value, None, wrap=True, select=True), r, 1, Qt.AlignTop)
                grid.addWidget(label(src, "faint"), r, 2, Qt.AlignTop | Qt.AlignRight)
            grid.setColumnStretch(0, 2)
            grid.setColumnStretch(1, 5)
            self.box.addLayout(grid)
        if note:
            self.box.addWidget(label(note, "faint", wrap=True))
        if source_keys:
            src = label("<br>".join(f"[{k}] {hardware.SOURCES[k]['title']} — "
                                     f"<span style='color:{C['eth']}'>{hardware.SOURCES[k]['url']}</span> "
                                     f"({hardware.SOURCES[k]['date']})" for k in source_keys), "faint", wrap=True, select=True)
            src.setTextFormat(Qt.RichText)
            self.box.addWidget(src)
        self.box.addStretch(1)


# --- switch page --------------------------------------------------------------------------

class SwitchPage(_EquipmentPage):
    kind = "switch"

    def __init__(self, action: Action):
        super().__init__(action)
        self.selected = 1
        self.analysis = sw.analyze([])
        imp = QToolButton()
        imp.setText("Import reading  ▾")
        imp.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(imp)
        menu.addAction("Paste from Port Statistics…", lambda: self.open_import("paste"))
        menu.addAction("Manual entry…", lambda: self.open_import("manual"))
        menu.addAction("CSV file…", lambda: self.open_import("csv"))
        menu.addAction("Screenshot (local OCR)…", lambda: self.open_import("ocr"))
        imp.setMenu(menu)
        self.import_btn = imp
        cable = QPushButton("Cable test guide…")
        cable.setToolTip("Read-only guide and result entry. VERA never runs a cable test; "
                         "the operator runs it on the switch page, in a maintenance window only.")
        cable.clicked.connect(self.open_cable)
        gd = QPushButton("Guide")
        gd.clicked.connect(lambda: self.open_guide([guide.SWITCH_READ, guide.CABLE_TEST]))
        self.header("Switch", "TP-Link TL-SG105E · V5.40",
                    "Import readings from the switch management screen. No supported automatic readout "
                    "has been verified for this revision.", [imp, cable, gd])
        # top: panel + compare beside the inspector (wide); panel, inspector, compare stacked (narrow)
        self.top = QGridLayout()
        self.top.setHorizontalSpacing(12)
        self.top.setVerticalSpacing(12)
        self.panel_card = Card("Front panel · port order as on the device")
        self.panel = SwitchPanel()
        self.panel.portClicked.connect(self.select_port)
        self.panel_card.box.addWidget(self.panel)
        self.panel_hint = label("Port map is planned, not verified on site. Device LEDs are drawn unlit: VERA cannot see them. "
                                "Colour comes only from the latest reading. Click a port to inspect it.", "faint", wrap=True)
        self.panel_card.box.addWidget(self.panel_hint)
        self.compare = CompareCard(self)
        self.inspector = PortInspector()
        self.col.addLayout(self.top)
        self.timeline = TimelineCard("Link and evidence timeline")
        self.col.addWidget(self.timeline)
        self.correlation = CorrelationCard(self)
        self.col.addWidget(self.correlation)
        self.snap_card = Card("Readings")
        self.snaps = make_table(["Observed", "Source", "Action", "Ports up", "ΔBadPkt", "Note"], mono=(3, 4), stretch=5)
        self.snaps.setToolTip("Double-click a reading to compare it with the one before it.")
        self.snaps._hscroll = True
        self.snaps.cellDoubleClicked.connect(self._snap_double)
        self.snap_card.box.addWidget(self.snaps)
        self.snap_more = label("", "faint")
        self.snap_card.box.addWidget(self.snap_more)
        self.col.addWidget(self.snap_card)
        self.bottom = QBoxLayout(QBoxLayout.LeftToRight)
        self.bottom.setSpacing(12)
        self.caps = CapabilityCard("Capability · what VERA can rely on", hardware.CAPABILITIES, source_keys=())
        self.bottom.addWidget(self.caps, 1)
        self.facts = CapabilityCard("Verified hardware facts · TL-SG105E V5.40", facts=hardware.SWITCH["facts"])
        self.bottom.addWidget(self.facts, 1)
        self.col.addLayout(self.bottom)
        self.col.addStretch(1)
        self._narrow = None
        self.render()

    # layout scaling
    def resizeEvent(self, e):
        super().resizeEvent(e)
        narrow = self.width() < 1120
        if narrow != self._narrow:
            self._narrow = narrow
            for w in (self.panel_card, self.compare, self.inspector):
                self.top.removeWidget(w)
            if narrow:
                self.top.addWidget(self.panel_card, 0, 0)
                self.top.addWidget(self.inspector, 1, 0)
                self.top.addWidget(self.compare, 2, 0)
                self.top.setColumnStretch(1, 0)
                self.inspector.setMinimumWidth(0)
                self.inspector.setMaximumWidth(16777215)
            else:
                self.top.addWidget(self.panel_card, 0, 0)
                self.top.addWidget(self.compare, 1, 0)
                self.top.addWidget(self.inspector, 0, 1, 3, 1)
                self.top.setColumnStretch(0, 1)
                self.inspector.setFixedWidth(450)
            for r in range(4):
                self.top.setRowStretch(r, 1 if (r == 2 and not narrow) else 0)
            self.bottom.setDirection(QBoxLayout.TopToBottom if narrow else QBoxLayout.LeftToRight)

    def open_import(self, mode: str) -> SwitchImportDialog:
        dlg = SwitchImportDialog(self, mode)
        self.exec_dialog(dlg)
        return dlg

    def open_cable(self) -> CableTestDialog:
        dlg = CableTestDialog(self)
        self.exec_dialog(dlg)
        return dlg

    def select_port(self, port: int) -> None:
        self.selected = port
        self.panel.selected = port
        self.panel.update()
        self._render_inspector()
        self._schedule_fit()

    def _snap_double(self, row: int, _col: int) -> None:
        snaps = list(reversed(self.analysis["snapshots"]))
        if row >= len(snaps):
            return
        b = snaps[row]
        a = snaps[row + 1] if row + 1 < len(snaps) else None
        if a:
            self.compare.select(a.get("id"), b.get("id"))

    def render(self) -> None:
        view = self.view
        recs = self.records()
        self.analysis = sw.analyze(recs)
        plan = hardware.port_plan(view.get("settings"))
        states = {}
        last_pair = {}
        for pair in self.analysis["pairs"]:
            for row in pair["cmp"]["ports"]:
                if row["b"] is not None:
                    last_pair[row["port"]] = row
        for port, item in self.analysis["latest"].items():
            st = dict(item["reading"])
            row = last_pair.get(port)
            st["error_delta"] = row["error_delta"] if row and row["b"] is item["reading"] else None
            st["discontinuity"] = row["discontinuity"] if row and row["b"] is item["reading"] else None
            states[port] = st
        self.panel.set_data(states, plan, self.selected)
        done = [f"{p['port']:02d}" for p in plan if p.get("status") != "planned"]
        self.panel_hint.setText(
            ("Port map is planned, not verified on site. " if not done else
             f"Cabling confirmed on site for port(s) {', '.join(done)}; the rest is planned. ")
            + "Device LEDs are drawn unlit: VERA cannot see them. Colour comes only from the latest reading. "
              "Click a port to inspect it.")
        self._render_status()
        self._render_inspector()
        self.compare.set_snapshots(self.analysis["snapshots"], self.analysis["chain"])
        router_recs = view.get("router") or []
        events = evidence.timeline(recs, router_recs, view.get("settings"), self.analysis)
        self.timeline.render(events, view.get("incidents") or [], view)
        self.correlation.set_data(view.get("incidents") or [], self.analysis, router_recs)
        # readings table (newest first, includes cable tests)
        rows, colors = [], []
        chain = list(reversed(self.analysis["chain"]))
        pair_by_b = {id(p["b"]["data"]): p["cmp"] for p in self.analysis["pairs"]}
        for rec in chain[:40]:
            d = rec["data"]
            cmp = pair_by_b.get(id(d))
            if sw.is_snapshot(d):
                up = sum(1 for p in d["ports"] if p.get("link") == "up")
                ports = f"{up}/{len(d['ports'])}"
                if cmp is None:
                    dbad = "first"
                elif cmp["discontinuity"]:
                    dbad = "reset"
                else:
                    vals = [r["error_delta"] for r in cmp["ports"] if r["error_delta"] is not None]
                    dbad = f"+{sum(vals):,}" if vals else "—"
            else:
                ports, dbad = "—", ""
            action = {"clear": "Clear recorded", "reboot": "Reboot recorded", "cable_test": "Cable test"}.get(d.get("event"), "")
            if d.get("cable_test"):
                action += ": " + ", ".join(f"{c['port']:02d} {sw.CABLE_RESULTS[c['result']]}" for c in d["cable_test"])
            src = SOURCES.get(d.get("source"), "?").split(" (")[0]
            if str(rec.get("id", "")).startswith("pending-"):
                src += " · saving…"
            rows.append([local_text(d["observed_ms"]), src, action, ports, dbad, d.get("note", "")])
            colors.append([None, C["text2"], C["warn"] if action else None, None,
                           C["warn"] if dbad not in ("", "—", "first", "+0") else C["text3"], C["text3"]])
        fill_table(self.snaps, rows, colors, max_rows=10)
        self.snap_more.setText(f"{len(chain) - 40} older readings not listed" if len(chain) > 40 else
                               ("" if chain else "No readings yet. Use Import reading."))
        self.snap_more.setVisible(bool(self.snap_more.text()))

    def _render_status(self) -> None:
        snaps = self.analysis["snapshots"]
        now = self.view.get("now_ms") or utc_ms()
        if not snaps:
            text = "No switch readings yet — Import reading › Paste from Port Statistics to begin."
        else:
            last = snaps[-1]["data"]
            up = sum(1 for p in last["ports"] if p.get("link") == "up")
            text = (f"Latest reading {local_text(last['observed_ms'])} ({age_text(now - last['observed_ms'])} ago) · "
                    f"{SOURCES.get(last.get('source'), '?').split(' (')[0]} · {up}/{len(last['ports'])} ports up · "
                    f"{len(snaps)} reading(s) on record")
        if self._pending:
            text += " · saving…"
        if self._unconfirmed:
            text += " · ⚠ a saved reading was not confirmed by storage"
        self.status.setText(text)

    def _render_inspector(self) -> None:
        plan = {p["port"]: p for p in hardware.port_plan(self.view.get("settings"))}
        port = self.selected
        self.inspector.show_port(port, plan.get(port, {"port": port}), self.analysis["latest"].get(port),
                                 sw.port_history(self.analysis, port), self.view)

    def tick(self) -> None:
        self._render_status()
        self.inspector.tick(self.view)


# --- router page --------------------------------------------------------------------------

ROUTER_TEMPLATE = """Rx Optical Power:
Tx Optical Power:
LOS:
ONT Registration Status:
Connection Status:
Online Duration:
System Run Time:
LAN1:
LAN2:
CPU Usage:
Memory Usage:
Alarm:
"""


class RouterImportDialog(QDialog):
    def __init__(self, page: "RouterPage", mode: str):
        super().__init__(page)
        self.page = page
        self.mode = mode          # paste | manual | log | ocr
        self.values: dict = {}
        self.log_events: list[dict] = []
        self._relay = _Relay()
        self._relay.done.connect(self._ocr_done)
        self.setObjectName("EquipmentDialog")
        self.setStyleSheet(STYLE)
        self.setWindowTitle("Router readings · Huawei HG8247U")
        self.resize(780, 720)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        lay.addWidget(label({"paste": "Paste router readings", "manual": "Type router readings",
                             "log": "Import router log", "ocr": "Screenshot · local OCR"}[mode], "title"))
        lay.addWidget(label({
            "paste": "Paste text copied from the router's status pages (optical, WAN, LAN, device information). Only authorised readings.",
            "manual": "Fill in the values you can see; leave the rest empty.",
            "log": "Choose a router log text file you are allowed to export. Times come from the router's clock and are shown as unverified.",
            "ocr": "Windows' built-in OCR reads a screenshot on this PC. Nothing is downloaded or uploaded and the image is not stored.",
        }[mode] + " Serials, MACs, LOID, account names, passwords and addresses are discarded before saving.", "muted", wrap=True))
        if mode in ("log", "ocr"):
            row = QHBoxLayout()
            self.pick = QPushButton("Choose log file…" if mode == "log" else "Choose screenshot…")
            self.pick.clicked.connect(lambda: self.choose_file())
            row.addWidget(self.pick)
            self.file_status = label("No file chosen.", "faint", wrap=True)
            row.addWidget(self.file_status, 1)
            lay.addLayout(row)
        self.text = QPlainTextEdit()
        self.text.setFont(QFont(MONO, 9))
        self.text.setMinimumHeight(150)
        if mode == "manual":
            self.text.setPlainText(ROUTER_TEMPLATE)
        else:
            self.text.setPlaceholderText("Rx Optical Power: -19.20 dBm\nTx Optical Power: 2.31 dBm\nConnection Status: Connected\nLAN2  Up  1000M  Full"
                                         if mode != "log" else "2026-12-20 14:03:11 ...")
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(250)
        self._debounce.timeout.connect(self.parse)
        self.text.textChanged.connect(self._debounce.start)
        lay.addWidget(self.text, 1)
        lay.addWidget(label("PREVIEW · ONLY THESE VALUES ARE SAVED", "card"))
        self.preview = make_table(["Plane", "Field", "Value"], stretch=2)
        self.preview.setSelectionMode(QAbstractItemView.NoSelection)
        lay.addWidget(self.preview)
        self.dropped = label("", "faint", wrap=True)
        lay.addWidget(self.dropped)
        self.observed = _ObservedRow()
        lay.addWidget(self.observed)
        self.note = QLineEdit()
        self.note.setMaxLength(240)
        self.note.setPlaceholderText("Optional note (addresses and secrets are removed)")
        lay.addWidget(self.note)
        self.warn = label("", "warn", wrap=True)
        lay.addWidget(self.warn)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.save_btn = QPushButton("Save readings" if mode != "log" else "Save log events")
        self.save_btn.setProperty("primary", True)
        self.save_btn.clicked.connect(self.save)
        row.addWidget(cancel)
        row.addWidget(self.save_btn)
        lay.addLayout(row)
        self.parse()

    def choose_file(self, path: str | None = None) -> None:
        if not path:
            filt = "Text logs (*.txt *.log *.csv)" if self.mode == "log" else "Images (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff)"
            path, _ = QFileDialog.getOpenFileName(self, "Choose file", str(Path.home()), filt)
        if not path:
            return
        if self.mode == "log":
            try:
                if Path(path).stat().st_size > 1_000_000:
                    raise ValueError("The file is larger than 1 MB; export a shorter period.")
                self.text.setPlainText(Path(path).read_text(encoding="utf-8-sig", errors="replace"))
                self.file_status.setText(Path(path).name)
            except (OSError, ValueError) as exc:
                self.file_status.setText(f"Could not read the file: {exc}")
            return
        if not self.page.confirm("Run local OCR?",
                                 "Run Windows' built-in OCR on this screenshot?\n\nIt runs only on this PC: nothing is "
                                 "downloaded or uploaded, the image is not copied or stored, and you review every value "
                                 "before saving."):
            self.file_status.setText("OCR cancelled.")
            return
        self.file_status.setText("Reading screenshot with Windows OCR…")
        self.pick.setEnabled(False)
        relay = self._relay

        def work():
            try:
                relay.done.emit(ocr.recognise(path), "")
            except ValueError as exc:
                relay.done.emit("", str(exc))
        threading.Thread(target=work, daemon=True).start()

    def _ocr_done(self, text: str, error: str) -> None:
        self.pick.setEnabled(True)
        if error:
            self.file_status.setText(error)
            return
        self.file_status.setText("Text recognised — check it against the screenshot before saving.")
        self.text.setPlainText(text)

    def parse(self) -> None:
        text = self.text.toPlainText()
        try:
            if self.mode == "log":
                res = rt.parse_log(text)
                self.log_events = res["events"]
                rows = [[e["category"], local_text(e["ts_ms"]) + " (router clock)", e["text"]] for e in self.log_events[-12:]]
                fill_table(self.preview, rows, [[None, C["text2"], C["warn"] if e["severity"] == "warning" else None]
                                                for e in self.log_events[-12:]], max_rows=8)
                self.dropped.setText(f"{len(self.log_events)} event(s) recognised; text is redacted and shortened."
                                     if self.log_events else "")
                self.warn.setText(" ".join(res["warnings"]) if text.strip() else "")
                if self.log_events:
                    self.observed.set_ms(self.log_events[-1]["ts_ms"])
            else:
                res = rt.parse_readings(text)
                self.values = res["values"]
                rows = [list(r) for r in rt.summary_rows(self.values)]
                fill_table(self.preview, rows, [[C["text3"], C["text2"], None] for _ in rows], max_rows=8)
                bits = []
                if res["redacted"]:
                    bits.append("Discarded, never stored: " + ", ".join(sorted(set(res["redacted"])))[:200])
                if res["unrecognised"]:
                    bits.append(f"{res['unrecognised']} line(s) not recognised (not stored).")
                self.dropped.setText(" · ".join(bits))
                self.warn.setText(" ".join(res["warnings"][:4]))
        except ValueError as exc:
            self.warn.setText(str(exc))
            self.values, self.log_events = {}, []
        self.save_btn.setEnabled(bool(self.log_events) if self.mode == "log" else bool(self.values))

    def save(self) -> None:
        self.parse()
        t = self.observed.ms()
        if t > utc_ms() + 300_000:
            self.warn.setText("The observation time is in the future.")
            return
        if self.mode == "log":
            if not self.log_events:
                return
            data = rt.build_record({}, t, "log", note=self.note.text(), log_events=self.log_events)
        else:
            if not self.values:
                self.warn.setText("Nothing recognised to save.")
                return
            data = rt.build_record(self.values, t, {"paste": "paste", "manual": "manual", "ocr": "ocr"}[self.mode],
                                   note=self.note.text())
        self.page.save(data)
        self.accept()


class PlaneCard(Card):
    def __init__(self, title: str, plane: str):
        super().__init__(title)
        self.plane = plane
        self.setMinimumWidth(220)
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(10)
        self.grid.setVerticalSpacing(4)
        self.box.addLayout(self.grid)
        self.box.addStretch(1)
        self.caption = label(hardware.PLANES[plane], "faint", wrap=True)
        self.box.addWidget(self.caption)

    def render(self, rows: list[tuple[str, str, str | None, str]]) -> None:
        """rows: (label, value, color, sub)"""
        clear_layout(self.grid)
        if not rows:
            self.grid.addWidget(label("No reading yet.", "faint"), 0, 0)
            return
        r = 0
        for name, value, color, sub in rows:
            self.grid.addWidget(label(name, "faint"), r, 0, Qt.AlignTop)
            v = label(value, None, wrap=True, select=True)
            v.setStyleSheet(f"color: {color or C['text']}; font-weight: 600;")
            self.grid.addWidget(v, r, 1)
            r += 1
            if sub:
                self.grid.addWidget(label(sub, "faint", wrap=True), r, 1)
                r += 1
        self.grid.setColumnStretch(1, 1)


class RouterPage(_EquipmentPage):
    kind = "router"

    def __init__(self, action: Action):
        super().__init__(action)
        b_paste = QPushButton("Paste readings…")
        b_paste.setProperty("primary", True)
        b_paste.clicked.connect(lambda: self.open_import("paste"))
        b_manual = QPushButton("Manual…")
        b_manual.clicked.connect(lambda: self.open_import("manual"))
        b_log = QPushButton("Import log…")
        b_log.clicked.connect(lambda: self.open_import("log"))
        b_ocr = QPushButton("Screenshot OCR…")
        b_ocr.clicked.connect(lambda: self.open_import("ocr"))
        b_guide = QPushButton("Guide")
        b_guide.clicked.connect(lambda: self.open_guide([guide.ROUTER_READ]))
        self.header("Router", "Huawei HG8247U · GPON ONT",
                    "Authorised readings pasted or imported by an operator. VERA never signs in to the router, "
                    "never polls it and stores no credentials or addresses.", [b_paste, b_manual, b_log, b_ocr, b_guide])
        self.planes = QGridLayout()
        self.planes.setHorizontalSpacing(12)
        self.planes.setVerticalSpacing(12)
        self.cards = {k: PlaneCard(t, k) for k, t in (("optical", "Optical · GPON"), ("wan", "WAN session"),
                                                      ("local", "Local LAN ports"), ("management", "Management"))}
        self.col.addLayout(self.planes)
        self.timeline = TimelineCard("Link timeline · optical → WAN → LAN → switch")
        self.col.addWidget(self.timeline)
        self.correlation = CorrelationCard(self)
        self.col.addWidget(self.correlation)
        self.hist_card = Card("Readings history")
        self.hist = make_table(["Observed", "Source", "Rx dBm", "Tx dBm", "LOS", "PON", "WAN", "Session", "LAN1", "LAN2",
                                "Uptime", "CPU", "Mem"], mono=(2, 3, 11, 12), stretch=1)
        self.hist._hscroll = True            # 13 columns: keep room for a horizontal scrollbar
        self.hist_card.box.addWidget(self.hist)
        self.hist_more = label("", "faint")
        self.hist_card.box.addWidget(self.hist_more)
        self.col.addWidget(self.hist_card)
        self.log_card = Card("Router log events (router clock — unverified)")
        self.logs = make_table(["Router time", "Plane", "Event"], stretch=2)
        self.log_card.box.addWidget(self.logs)
        self.col.addWidget(self.log_card)
        self.caps = CapabilityCard("Capability and limits", hardware.ROUTER_CAPABILITIES, source_keys=(),
                                   note=hardware.ROUTER["note"])
        self.col.addWidget(self.caps)
        self.col.addStretch(1)
        self._cols = None
        self._place_cards(4)
        self.render()

    def _place_cards(self, cols: int) -> None:
        if cols == self._cols:
            return
        self._cols = cols
        for card in self.cards.values():
            self.planes.removeWidget(card)
        for i, card in enumerate(self.cards.values()):
            self.planes.addWidget(card, i // cols, i % cols)
        for c in range(4):
            self.planes.setColumnStretch(c, 1 if c < cols else 0)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_cards(4 if self.width() >= 1180 else 2 if self.width() >= 620 else 1)

    def open_import(self, mode: str) -> RouterImportDialog:
        dlg = RouterImportDialog(self, mode)
        self.exec_dialog(dlg)
        return dlg

    def _fresh(self, item: dict | None) -> str:
        if not item:
            return ""
        now = self.view.get("now_ms") or utc_ms()
        src = SOURCES.get(item.get("source"), "?").split(" (")[0].split(",")[0].lower()
        return f"{age_text(now - item['observed_ms'], precise=False)} ago · {src}"

    def render(self) -> None:
        recs = self.records()
        self._render_planes(recs)
        self._render_rest(recs)

    def _render_planes(self, recs: list[dict]) -> None:
        view = self.view
        lv = rt.latest_values([r for r in recs if (r.get("data") or {}).get("source") != "log"])
        now = view.get("now_ms") or utc_ms()
        # optical
        rows = []
        o = lambda k: lv.get(f"optical.{k}")  # noqa: E731
        if o("rx_dbm"):
            ref = o("rx_reference")
            rows.append(("Rx power", f"{o('rx_dbm')['value']:.2f} dBm", C["inet"],
                         self._fresh(o("rx_dbm")) + (f" · router's reference: {ref['value']}" if ref else " · no threshold applied")))
        if o("tx_dbm"):
            ref = o("tx_reference")
            rows.append(("Tx power", f"{o('tx_dbm')['value']:.2f} dBm", None,
                         self._fresh(o("tx_dbm")) + (f" · router's reference: {ref['value']}" if ref else "")))
        if lv.get("los"):
            los = lv["los"]["value"]
            rows.append(("LOS", "ALARM" if los else "Off", C["crit"] if los else C["ok"], self._fresh(lv["los"])))
        if lv.get("pon_state"):
            rows.append(("PON", lv["pon_state"]["value"], None, self._fresh(lv["pon_state"])))
        extra = [f"{o(k)['value']:g}{u}" for k, u in (("temperature_c", " °C"), ("voltage_v", " V"), ("bias_ma", " mA")) if o(k)]
        if extra:
            rows.append(("Module", " · ".join(extra), C["text2"], ""))
        self.cards["optical"].render(rows)
        # wan
        rows = []
        if lv.get("wan"):
            st = lv["wan"]["value"]
            rows.append(("State", st.capitalize(), {"connected": C["ok"], "disconnected": C["crit"], "connecting": C["warn"]}.get(st),
                         self._fresh(lv["wan"])))
        if lv.get("wan_session_s"):
            since = lv.get("wan_since_ms", {}).get("value")
            rows.append(("Session", age_text(lv["wan_session_s"]["value"] * 1000), None,
                         f"started ≈ {local_text(since)} (derived)" if since else ""))
        if lv.get("wan_address"):
            cls = {"private": "Private", "cgnat": "Carrier-grade NAT", "public": "Public", "link-local": "Link-local",
                   "none": "None"}.get(lv["wan_address"]["value"], lv["wan_address"]["value"])
            rows.append(("Address", cls, C["text2"], "class only; the address is not stored"))
        self.cards["wan"].render(rows)
        # local
        rows = []
        uplink = f"→ switch port 01 ({hardware.port_plan(view.get('settings'))[0]['status']})"
        lans = sorted((k.split(".")[1], v) for k, v in lv.items() if k.startswith("lan."))
        if not any(p == "2" for p, _ in lans):
            lans.append(("2", None))
        for port, item in sorted(lans):
            if item is None:
                rows.append((f"LAN{port}", "No reading", C["text3"], uplink if port == "2" else ""))
                continue
            v = item["value"]
            txt = {"up": "Up", "down": "Down"}.get(v.get("link"), "Unknown")
            if v.get("speed_mbps"):
                txt += f" · {v['speed_mbps']}M {(v.get('duplex') or '')}".rstrip()
            sub = self._fresh(item) + (f" · {uplink}" if port == "2" else "")
            rows.append((f"LAN{port}", txt, C["ok"] if v.get("link") == "up" else C["crit"] if v.get("link") == "down" else None, sub))
        self.cards["local"].render(rows)
        # management
        rows = []
        if lv.get("uptime_s"):
            boot = lv.get("boot_ms", {}).get("value")
            rows.append(("Uptime", age_text(lv["uptime_s"]["value"] * 1000), None,
                         (f"booted ≈ {local_text(boot)} (derived) · " if boot else "") + self._fresh(lv["uptime_s"])))
        if lv.get("cpu_pct"):
            rows.append(("CPU", f"{lv['cpu_pct']['value']:g} %", None, self._fresh(lv["cpu_pct"])))
        if lv.get("memory_pct"):
            rows.append(("Memory", f"{lv['memory_pct']['value']:g} %", None, self._fresh(lv["memory_pct"])))
        if lv.get("alarms"):
            rows.append(("Alarms", "; ".join(lv["alarms"]["value"][:3]), C["warn"], self._fresh(lv["alarms"])))
        self.cards["management"].render(rows)
        chain = rt.chronological([r for r in recs if r["data"].get("source") != "log"])
        last = chain[-1]["data"] if chain else None
        text = (f"Latest reading {local_text(last['observed_ms'])} ({age_text(now - last['observed_ms'])} ago) · "
                f"{len(chain)} reading(s) on record" if last else "No router readings yet.")
        if self._pending:
            text += " · saving…"
        if self._unconfirmed:
            text += " · ⚠ a saved reading was not confirmed by storage"
        self.status.setText(text)

    def _render_rest(self, recs: list[dict]) -> None:
        view = self.view
        # timeline + correlation (router evidence plus switch context)
        switch_recs = view.get("switch") or []
        analysis = sw.analyze(switch_recs)
        events = evidence.timeline(switch_recs, recs, view.get("settings"), analysis)
        self.timeline.render(events, view.get("incidents") or [], view)
        self.correlation.set_data(view.get("incidents") or [], analysis, recs)
        # history
        chain = list(reversed(rt.chronological([r for r in recs if r["data"].get("source") != "log"])))
        rows, colors = [], []
        for rec in chain[:30]:
            d = rec["data"]
            opt = d.get("optical") or {}
            lan = d.get("lan") or {}
            lt = lambda p: ({"up": "up", "down": "down"}.get((lan.get(p) or {}).get("link"), "—")  # noqa: E731
                            + (f" {lan[p]['speed_mbps']}M" if (lan.get(p) or {}).get("speed_mbps") else ""))
            src = SOURCES.get(d.get("source"), "?").split(" (")[0].split(",")[0]
            if str(rec.get("id", "")).startswith("pending-"):
                src += " · saving…"
            rows.append([local_text(d["observed_ms"]), src,
                         f"{opt['rx_dbm']:.2f}" if "rx_dbm" in opt else "—", f"{opt['tx_dbm']:.2f}" if "tx_dbm" in opt else "—",
                         {True: "ALARM", False: "off"}.get(d.get("los"), "—"), d.get("pon_o_state") or ("set" if d.get("pon_state") else "—"),
                         d.get("wan") or "—", age_text(d["wan_session_s"] * 1000) if d.get("wan_session_s") is not None else "—",
                         lt("1"), lt("2"), age_text(d["uptime_s"] * 1000) if d.get("uptime_s") is not None else "—",
                         f"{d['cpu_pct']:g}%" if d.get("cpu_pct") is not None else "—",
                         f"{d['memory_pct']:g}%" if d.get("memory_pct") is not None else "—"])
            colors.append([None, C["text2"], C["inet"], None, C["crit"] if d.get("los") else C["text2"], None,
                           {"connected": C["ok"], "disconnected": C["crit"]}.get(d.get("wan"), C["text3"]), None,
                           C["crit"] if (lan.get("1") or {}).get("link") == "down" else None,
                           C["crit"] if (lan.get("2") or {}).get("link") == "down" else None, None, None, None])
        fill_table(self.hist, rows, colors, max_rows=10)
        self.hist_more.setText("No router readings yet — use Paste readings." if not chain else
                               (f"{len(chain) - 30} older readings not listed" if len(chain) > 30 else ""))
        self.hist_more.setVisible(bool(self.hist_more.text()))
        # logs
        logs = []
        for rec in rt.chronological(recs):
            for e in rec["data"].get("log_events") or ():
                logs.append(e)
        logs.sort(key=lambda e: e["ts_ms"], reverse=True)
        fill_table(self.logs, [[local_text(e["ts_ms"]), e["category"], e["text"]] for e in logs[:60]],
                   [[C["text2"], C["text3"], C["warn"] if e.get("severity") == "warning" else None] for e in logs[:60]], max_rows=8)
        self.log_card.setVisible(bool(logs))

    def tick(self) -> None:
        # freshness ages change every refresh; plane cards and the status line are cheap to redraw
        self._render_planes(self.records())


__all__ = ["SwitchPage", "RouterPage", "SwitchPanel", "EvidenceTimeline", "SwitchImportDialog",
           "RouterImportDialog", "CableTestDialog", "GuideDialog"]
