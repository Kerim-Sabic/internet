"""VERA main window: sidebar, global status bar, time range, command palette, shortcuts.

Shell(action) is a QMainWindow. The lead owns state: the shell only *requests* changes
through action(name, payload) and reflects whatever the next view says.

    shell = Shell(action)
    shell.set_page("overview", OverviewPage(action))
    shell.navigate("overview")          # lead calls this after action('navigate', {'page': ...})
    shell.refresh(view)                 # every ~2 s; only the current page is refreshed
    shell.current_key                   # 'overview'
"""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QDate, QDateTime, QEvent, QPointF, QRectF, QSize, Qt, QTime, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QDateTimeEdit, QDialog, QDialogButtonBox, QFrame,
                               QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
                               QMenu, QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QStyle,
                               QStyledItemDelegate, QStyleOptionViewItem, QVBoxLayout, QWidget)

from app.timeutil import ZONE, duration, local, utc_ms
from app.ui import icons
from app.ui.i18n import lang_of, status as status_tr, tr
from app.ui.theme import (C, ElidedLabel, Pill, alpha, caps_font, font, label, mix, tone, tone_color)

log = logging.getLogger(__name__)
Action = Callable[[str, dict], None]

GROUPS: tuple[tuple[str, tuple[tuple[str, str, str], ...]], ...] = (
    ("Overview", (("overview", "Overview", "overview"), ("topology", "Topology", "topology"),
                  ("incidents", "Incidents", "incidents"), ("replay", "Replay", "replay"))),
    ("Infrastructure", (("ethernet", "Ethernet", "ethernet"), ("wifi", "Wi-Fi", "wifi"),
                        ("switch", "Switch", "switch"), ("router", "Router", "router"), ("dns", "DNS", "dns"),
                        ("devices", "Devices", "devices"))),
    ("Business", (("operations", "Operations", "operations"), ("staff", "Staff reports", "staff"),
                  ("changes", "Changes", "changes"))),
    ("Intelligence", (("analytics", "Analytics", "analytics"), ("reliability", "Reliability", "reliability"),
                      ("reports", "Reports", "reports"))),
    ("System", (("health", "Health", "health"), ("settings", "Settings", "settings"),
                ("verification", "Verification", "verification"), ("raw", "Raw data", "raw"))),
)
PAGES: dict[str, tuple[str, str]] = {k: (lbl, ic) for _, items in GROUPS for k, lbl, ic in items}
RANGES: tuple[tuple[str, int], ...] = (("1m", 60), ("5m", 300), ("15m", 900), ("1h", 3600), ("6h", 21600),
                                       ("24h", 86400), ("7d", 604800), ("30d", 2592000))
PAGE_SHORTCUTS = ("overview", "topology", "incidents", "replay", "ethernet", "wifi", "switch", "router", "dns")
DEFAULT_SITE = "Vera Italia"
CITY = "Sarajevo"
MIN_SIZE = (940, 500)       # usable on a 1920x1080 display at 200% (960x540 logical minus the taskbar)
AUTO_COLLAPSE = 1180        # window width below which the sidebar becomes an icon rail
# action('pause', {}) freezes screen updates only; the recorder keeps running.
PAUSE_LABEL = "Pause live updates"
RESUME_LABEL = "Resume live updates"
PAUSED_TEXT = "Live updates paused"


def sarajevo_ms(value: QDateTime | dt.datetime) -> int:
    """Interpret the wall-clock fields as Europe/Sarajevo time and return UTC ms."""
    if isinstance(value, QDateTime):
        d, t = value.date(), value.time()
        value = dt.datetime(d.year(), d.month(), d.day(), t.hour(), t.minute(), t.second())
    return int(value.replace(tzinfo=ZONE).timestamp() * 1000)


def _qdt(ms: int) -> QDateTime:
    t = local(ms)
    return QDateTime(QDate(t.year, t.month, t.day), QTime(t.hour, t.minute, t.second))


def _version() -> str:
    try:
        import app
        return str(getattr(app, "__version__", "") or "dev")
    except Exception:  # pragma: no cover
        return "dev"


# ---------------------------------------------------------------- sidebar

class Brand(QWidget):
    """Wordmark: original V-path mark, VERA, Network Intelligence."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.collapsed = False
        self.setFixedHeight(56)
        self.setAccessibleName("VERA Network Intelligence")

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        m = QRectF(14, 12, 32, 32)
        p.setPen(QPen(QColor(C.LINE2), 1))
        p.setBrush(QColor(C.BG3))
        p.drawRoundedRect(m, 8, 8)
        # two converging paths (Ethernet, Wi-Fi) meeting at one verified point
        pen = QPen(QColor(C.ETH), 2.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(m.left() + 9, m.top() + 9), QPointF(m.center().x(), m.bottom() - 9))
        pen.setColor(QColor(C.WIFI))
        p.setPen(pen)
        p.drawLine(QPointF(m.right() - 9, m.top() + 9), QPointF(m.center().x(), m.bottom() - 9))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(C.INK))
        p.drawEllipse(QPointF(m.center().x(), m.bottom() - 9), 2.6, 2.6)
        if self.collapsed:
            return
        f = font(16, QFont.Weight.Bold)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 2.2)
        p.setFont(f)
        p.setPen(QColor(C.INK))
        p.drawText(QRectF(56, 11, 160, 20), Qt.AlignmentFlag.AlignVCenter, "VERA")
        p.setFont(font(11))
        p.setPen(QColor(C.INK3))
        p.drawText(QRectF(56, 30, 160, 16), Qt.AlignmentFlag.AlignVCenter, "Network Intelligence")


class NavButton(QAbstractButton):
    def __init__(self, key: str, text: str, icon_name: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.key, self._text, self._icon = key, text, icon_name
        self.collapsed = False
        self.badge: tuple[str, str] | None = None
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setFixedHeight(30)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(text)
        self.setToolTip("")

    def text(self) -> str:  # noqa: D401
        return self._text

    def set_text(self, text: str) -> None:
        if text != self._text:
            self._text = text
            self.setAccessibleName(text)
            self.setToolTip(text if self.collapsed else "")
            self.update()

    def set_badge(self, text: str | None, tone_name: str = "idle") -> None:
        b = (text, tone_name) if text else None
        if b != self.badge:
            self.badge = b
            self.update()

    def set_collapsed(self, c: bool) -> None:
        self.collapsed = c
        self.setToolTip(self._text if c else "")
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(48 if self.collapsed else 200, 30)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(40, 30)

    def enterEvent(self, e) -> None:  # noqa: N802
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:  # noqa: N802
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(8, 1, -8, -1)
        hover = self.underMouse()
        if self.isChecked() or hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(C.BG4 if self.isChecked() else C.BG3))
            p.drawRoundedRect(r, 7, 7)
        if self.isChecked():
            p.setBrush(QColor(C.INK))
            p.drawRoundedRect(QRectF(r.left() - 8, r.top() + 8, 3, r.height() - 16), 1.5, 1.5)
        if self.hasFocus():
            p.setPen(QPen(QColor(C.ETH), 1.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 7, 7)
        col = C.INK if (self.isChecked() or hover) else C.INK2
        ic = QRectF(r.left() + (r.width() - 18) / 2 if self.collapsed else r.left() + 10, r.center().y() - 9, 18, 18)
        icons.paint(p, self._icon, ic, col, 1.6)
        if self.badge and self.collapsed:
            p.setPen(QPen(QColor(C.BG1), 2))
            p.setBrush(tone_color(self.badge[1]))
            p.drawEllipse(QPointF(ic.right() + 1, ic.top() + 2), 4, 4)
        if self.collapsed:
            return
        p.setFont(font(13, QFont.Weight.DemiBold if self.isChecked() else QFont.Weight.Normal))
        p.setPen(QColor(col))
        tx = ic.right() + 11
        bw = 0
        if self.badge:
            bf = font(11, QFont.Weight.DemiBold)
            fm = QFontMetrics(bf)
            bw = fm.horizontalAdvance(self.badge[0]) + 12
            br = QRectF(r.right() - 8 - bw, r.center().y() - 9, bw, 18)
            tc = tone_color(self.badge[1])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(alpha(tc, 0.18))
            p.drawRoundedRect(br, 9, 9)
            p.setFont(bf)
            p.setPen(mix(tc, C.INK, 0.3))
            p.drawText(br, Qt.AlignmentFlag.AlignCenter, self.badge[0])
            p.setFont(font(13, QFont.Weight.DemiBold if self.isChecked() else QFont.Weight.Normal))
            p.setPen(QColor(col))
        tw = r.right() - tx - (bw + 14 if bw else 8)
        p.drawText(QRectF(tx, r.top(), tw, r.height()), Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(self._text, Qt.TextElideMode.ElideRight, int(tw)))


class StatusLine(QWidget):
    """Footer row: coloured dot + text, collapsible to the dot only."""

    def __init__(self, icon_name: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._icon = icon_name
        self._text = ""
        self._tone = "idle"
        self.collapsed = False
        self.setFixedHeight(22)

    def set(self, text: str, tone_name: str) -> None:
        if (text, tone_name) != (self._text, self._tone):
            self._text, self._tone = text, tone_name
            self.setToolTip(text)
            self.setAccessibleName(text)
            self.update()

    def text(self) -> str:
        return self._text

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        x = 22.0 if not self.collapsed else self.width() / 2 - 8
        col = tone_color(self._tone) if self._tone != "idle" else QColor(C.INK3)
        icons.paint(p, self._icon, QRectF(x, 3, 16, 16), col, 1.6)
        if self.collapsed:
            return
        p.setFont(font(12))
        p.setPen(QColor(C.INK2))
        w = self.width() - x - 30
        p.drawText(QRectF(x + 26, 0, w, self.height()), Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(self._text, Qt.TextElideMode.ElideRight, int(w)))


class Sidebar(QFrame):
    navigate = Signal(str)
    toggled = Signal(bool)
    WIDE, COMPACT, NARROW = 232, 204, 64

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("sidebar")
        self.setStyleSheet(f"#sidebar {{ background: {C.BG0}; border-right: 1px solid {C.LINE}; }}")
        self.collapsed = False
        self.lang = "en"
        self.buttons: dict[str, NavButton] = {}
        self._group_labels: list[QLabel] = []
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 10)
        root.setSpacing(0)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 8, 0)
        self._top = top
        self.brand = Brand()
        top.addWidget(self.brand, 1)
        self.collapse_btn = QPushButton()
        self.collapse_btn.setProperty("kind", "ghost")
        self.collapse_btn.setIcon(icons.icon("sidebar"))
        self.collapse_btn.setIconSize(QSize(16, 16))
        self.collapse_btn.setFixedSize(28, 28)
        self.collapse_btn.setToolTip("Collapse sidebar  (Ctrl+B)")
        self.collapse_btn.setAccessibleName("Toggle sidebar")
        self.collapse_btn.clicked.connect(lambda: self.set_collapsed(not self.collapsed))
        top.addWidget(self.collapse_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(top)
        root.addSpacing(6)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        inner.setStyleSheet("background: transparent;")
        nav = QVBoxLayout(inner)
        nav.setContentsMargins(0, 0, 0, 0)
        nav.setSpacing(1)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        for gname, items in GROUPS:
            gl = QLabel(gname)
            gl.setFont(caps_font(11))
            gl.setStyleSheet(f"color: {C.INK3}; padding: 10px 0 3px 20px;")
            self._group_labels.append(gl)
            nav.addWidget(gl)
            for key, text, ic in items:
                b = NavButton(key, text, ic)
                b.clicked.connect(lambda _=False, k=key: self.navigate.emit(k))
                self.group.addButton(b)
                self.buttons[key] = b
                nav.addWidget(b)
        nav.addStretch(1)
        scroll.setWidget(inner)
        scroll.viewport().setStyleSheet("background: transparent;")
        scroll.verticalScrollBar().setStyleSheet(
            "QScrollBar:vertical { width: 6px; margin: 0; background: transparent; }"
            f"QScrollBar::handle:vertical {{ background: {C.LINE}; border-radius: 3px; min-height: 30px; }}"
            f"QScrollBar::handle:vertical:hover {{ background: {C.LINE3}; }}")
        self.scroll = scroll
        root.addWidget(scroll, 1)

        foot = QFrame()
        foot.setStyleSheet(f"QFrame {{ border-top: 1px solid {C.LINE}; }}")
        fl = QVBoxLayout(foot)
        fl.setContentsMargins(0, 10, 0, 0)
        fl.setSpacing(4)
        self.rec_line = StatusLine("record")
        self.db_line = StatusLine("database")
        self.version = QLabel(f"VERA {_version()}")
        self.version.setStyleSheet(f"color: {C.INK3}; font-size: 11px; padding-left: 22px; border: none;")
        for w in (self.rec_line, self.db_line):
            w.setStyleSheet("border: none;")
            fl.addWidget(w)
        fl.addSpacing(2)
        fl.addWidget(self.version)
        root.addWidget(foot)
        self.rec_line.set("Recording state unknown", "idle")
        self.db_line.set("Database not checked", "idle")
        self.wide = self.WIDE
        self.setFixedWidth(self.wide)

    def set_wide(self, px: int) -> None:
        """Expanded width: WIDE on roomy windows, COMPACT on laptop-sized ones."""
        if px != self.wide:
            self.wide = px
            if not self.collapsed:
                self.setFixedWidth(px)

    def set_collapsed(self, collapsed: bool) -> None:
        if collapsed == self.collapsed:
            return
        self.collapsed = collapsed
        self.setFixedWidth(self.NARROW if collapsed else self.wide)
        self.brand.collapsed = collapsed
        self.brand.setVisible(not collapsed)
        self.brand.update()
        for gl, (gname, _) in zip(self._group_labels, GROUPS):
            gl.setText("" if collapsed else tr(self.lang, gname))
            gl.setFixedHeight(10 if collapsed else gl.sizeHint().height())
        for b in self.buttons.values():
            b.set_collapsed(collapsed)
        for w in (self.rec_line, self.db_line):
            w.collapsed = collapsed
            w.update()
        self.version.setVisible(not collapsed)
        self.collapse_btn.setIcon(icons.icon("chevron-right" if collapsed else "sidebar"))
        self._top.setContentsMargins(18 if collapsed else 0, 14 if collapsed else 0, 8, 14 if collapsed else 0)
        self.collapse_btn.setToolTip(tr(self.lang, ("Expand" if collapsed else "Collapse") + " sidebar  (Ctrl+B)"))
        self.toggled.emit(collapsed)

    def retranslate(self, lang: str) -> None:
        self.lang = lang
        for gl, (gname, items) in zip(self._group_labels, GROUPS):
            gl.setText("" if self.collapsed else tr(lang, gname))
            for key, text, _ic in items:
                self.buttons[key].set_text(tr(lang, text))
        self.collapse_btn.setToolTip(tr(lang, ("Expand" if self.collapsed else "Collapse") + " sidebar  (Ctrl+B)"))
        self.collapse_btn.setAccessibleName(tr(lang, "Toggle sidebar"))
        if self.rec_line.text() in ("Recording state unknown", tr("bs", "Recording state unknown")):
            self.rec_line.set(tr(lang, "Recording state unknown"), "idle")
        if self.db_line.text() in ("Database not checked", tr("bs", "Database not checked")):
            self.db_line.set(tr(lang, "Database not checked"), "idle")

    def set_current(self, key: str) -> None:
        b = self.buttons.get(key)
        if b is not None:
            b.setChecked(True)
        else:
            self.group.setExclusive(False)
            for x in self.buttons.values():
                x.setChecked(False)
            self.group.setExclusive(True)

    def update_view(self, view: dict) -> None:
        summary = view.get("summary") if isinstance(view.get("summary"), dict) else {}
        active = summary.get("active")
        if isinstance(active, int) and active > 0:
            self.buttons["incidents"].set_badge(str(active), "bad")
        else:
            self.buttons["incidents"].set_badge(None)
        rec, paused = view.get("recording"), view.get("paused")
        sess = view.get("session_ms")
        span = f" · {duration(sess)}" if sess is not None else ""
        lang = self.lang
        if rec:  # 'paused' only freezes the screen; recording carries on
            self.rec_line.set(tr(lang, "Recording") + span, "ok")
        elif rec is False:
            self.rec_line.set(tr(lang, "Not recording"), "bad")
        db = view.get("db_ok")
        if db is True:
            self.db_line.set(tr(lang, "Database OK"), "ok")
        elif db is False:
            self.db_line.set(tr(lang, "Database unavailable"), "bad")


# ---------------------------------------------------------------- top bars

class Segmented(QFrame):
    """Row of exclusive checkable buttons in an inset box."""

    clicked = Signal(str)

    def __init__(self, items: list[tuple[str, str]], parent: QWidget | None = None, tooltips: dict | None = None):
        super().__init__(parent)
        self.setProperty("segbox", True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self.buttons: dict[str, QPushButton] = {}
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        for key, text in items:
            b = QPushButton(text)
            b.setProperty("kind", "seg")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            if tooltips and key in tooltips:
                b.setToolTip(tooltips[key])
            b.clicked.connect(lambda _=False, k=key: self.clicked.emit(k))
            self.group.addButton(b)
            self.buttons[key] = b
            lay.addWidget(b)

    def set_labels(self, labels: dict[str, str], tooltips: dict[str, str] | None = None) -> None:
        for key, b in self.buttons.items():
            if key in labels:
                b.setText(labels[key])
            if tooltips and key in tooltips:
                b.setToolTip(tooltips[key])

    def set_current(self, key: str | None) -> None:
        b = self.buttons.get(key) if key is not None else None
        if b is not None:
            if not b.isChecked():
                b.setChecked(True)
            return
        self.group.setExclusive(False)
        for x in self.buttons.values():
            x.setChecked(False)
        self.group.setExclusive(True)

    def current(self) -> str | None:
        for k, b in self.buttons.items():
            if b.isChecked():
                return k
        return None


class TopBar(QFrame):
    def __init__(self, shell: "Shell"):
        super().__init__()
        self.setObjectName("topbar")
        self.setStyleSheet(f"#topbar {{ background: {C.BG1}; border-bottom: 1px solid {C.LINE}; }}")
        self.setFixedHeight(52)
        self.level = 0
        self.lang = "en"
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 0, 16, 0)
        lay.setSpacing(10)
        self.site = QPushButton(f"{DEFAULT_SITE}  •  {CITY}")
        self.site.setProperty("kind", "ghost")
        self.site.setIcon(icons.icon("site", C.INK2, C.INK))
        self.site.setIconSize(QSize(16, 16))
        self.site.setFont(font(14, QFont.Weight.DemiBold))
        self.site.setStyleSheet(f"color: {C.INK};")
        self.site.setToolTip("Site settings")
        self.site.setCursor(Qt.CursorShape.PointingHandCursor)
        lay.addWidget(self.site)
        div = QFrame()
        div.setFixedSize(1, 22)
        div.setStyleSheet(f"background: {C.LINE2};")
        lay.addWidget(div)
        self.condition = Pill("No data yet", "idle", size=13)
        lay.addWidget(self.condition)
        self.paused = QPushButton(PAUSED_TEXT)
        self.paused.setIcon(icons.icon("pause", C.WARN, C.WARN))
        self.paused.setIconSize(QSize(12, 12))
        self.paused.setCursor(Qt.CursorShape.PointingHandCursor)
        self.paused.setToolTip("The screen is frozen; recording continues in the background. Click to resume.")
        self.paused.setStyleSheet(
            f"QPushButton {{ color: {C.WARN}; background: #2A2110; border: 1px solid #5A4718; border-radius: 12px;"
            f" padding: 3px 10px; font-weight: 600; font-size: 12px; }}"
            f"QPushButton:hover {{ border-color: {C.WARN}; }} QPushButton:focus {{ border-color: {C.ETH}; }}")
        self.paused.hide()
        lay.addWidget(self.paused)
        self.headline = ElidedLabel("")
        self.headline.setStyleSheet(f"color: {C.INK2};")
        self.headline.setMinimumWidth(40)
        lay.addWidget(self.headline, 3)
        lay.addStretch(1)
        self.clock = QLabel("")
        self.clock.setFont(font(13, QFont.Weight.DemiBold))
        self.clock.setStyleSheet(f"color: {C.INK};")
        self.clock.setToolTip("Local time in Sarajevo (Europe/Sarajevo)")
        lay.addWidget(self.clock)
        self.clock_zone = QLabel(CITY)
        self.clock_zone.setStyleSheet(f"color: {C.INK3}; font-size: 12px;")
        lay.addWidget(self.clock_zone)
        lay.addSpacing(4)
        self.recording = QPushButton("Recording —")
        self.recording.setProperty("kind", "ghost")
        self.recording.setIconSize(QSize(12, 12))
        self.recording.setCursor(Qt.CursorShape.PointingHandCursor)
        self.recording.setToolTip("Recording controls")
        lay.addWidget(self.recording)
        self.search = QPushButton("Search")
        self.search.setIcon(icons.icon("search"))
        self.search.setIconSize(QSize(15, 15))
        self.search.setToolTip("Command palette  (Ctrl+K)")
        self.search.setCursor(Qt.CursorShape.PointingHandCursor)
        self.search_hint = QLabel("Ctrl K", self.search)
        lay.addWidget(self.search)
        self.export = QPushButton("Export")
        self.export.setIcon(icons.icon("export"))
        self.export.setIconSize(QSize(15, 15))
        self.export.setToolTip("Export data  (Ctrl+E)")
        self.export.setCursor(Qt.CursorShape.PointingHandCursor)
        lay.addWidget(self.export)
        self.report = QPushButton("Report a problem")
        self.report.setProperty("kind", "primary")
        self.report.setIcon(icons.icon("flag", C.BG0, C.BG0, 1.9))
        self.report.setIconSize(QSize(15, 15))
        self.report.setToolTip("Record what staff noticed  (Ctrl+Shift+R)")
        self.report.setCursor(Qt.CursorShape.PointingHandCursor)
        lay.addWidget(self.report)
        self.search_hint.setStyleSheet(
            f"color: {C.INK3}; background: {C.BG1}; border: 1px solid {C.LINE2}; border-radius: 4px;"
            "font-size: 10px; padding: 0 4px;")
        self.search.setStyleSheet("QPushButton { padding-right: 58px; text-align: left; }")
        self.search.installEventFilter(self)

    def eventFilter(self, obj, ev):  # noqa: N802
        if obj is self.search and ev.type() == QEvent.Type.Resize:
            h = self.search_hint
            h.adjustSize()
            h.move(self.search.width() - h.width() - 9, (self.search.height() - h.height()) // 2)
        return False

    def compact(self, level: int) -> None:
        """0 = full labels, 1 = icon-only search/export, 2 = shortest labels (window near its minimum)."""
        self.level = level
        lang = self.lang
        narrow = level >= 1
        self.clock_zone.setVisible(not narrow)
        self.export.setText("" if narrow else tr(lang, "Export"))
        self.export.setAccessibleName(tr(lang, "Export"))
        self.search.setText("" if narrow else tr(lang, "Search"))
        self.search.setAccessibleName(tr(lang, "Search and commands"))
        self.search_hint.setVisible(not narrow)
        self.search.setStyleSheet("" if narrow else "QPushButton { padding-right: 58px; text-align: left; }")
        self.report.setText(tr(lang, "Report") if level >= 2 else tr(lang, "Report a problem"))
        self.report.setAccessibleName(tr(lang, "Report a problem"))
        self.paused.setText(tr(lang, "chip|Paused") if level >= 2 else tr(lang, PAUSED_TEXT))

    def retranslate(self, lang: str) -> None:
        self.lang = lang
        self.site.setToolTip(tr(lang, "Site settings"))
        self.paused.setToolTip(tr(lang, "The screen is frozen; recording continues in the background. "
                                        "Click to resume."))
        self.clock.setToolTip(tr(lang, "Local time in Sarajevo (Europe/Sarajevo)"))
        self.recording.setToolTip(tr(lang, "Recording controls"))
        self.search.setToolTip(tr(lang, "Command palette  (Ctrl+K)"))
        self.export.setToolTip(tr(lang, "Export data  (Ctrl+E)"))
        self.report.setToolTip(tr(lang, "Record what staff noticed  (Ctrl+Shift+R)"))
        self.compact(self.level)


class SubBar(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName("subbar")
        self.setStyleSheet(f"#subbar {{ background: {C.BG1}; border-bottom: 1px solid {C.LINE}; }}")
        self.setFixedHeight(44)
        self.lang, self.level, self.key = "en", 0, ""
        lay = QHBoxLayout(self)
        lay.setContentsMargins(18, 0, 16, 0)
        lay.setSpacing(10)
        self.icon = QLabel()
        self.icon.setFixedSize(18, 18)
        lay.addWidget(self.icon)
        self.title = QLabel("")
        self.title.setFont(font(15, QFont.Weight.DemiBold))
        lay.addWidget(self.title)
        self.window = ElidedLabel("")
        self.window.setStyleSheet(f"color: {C.INK3}; font-size: 12px;")
        lay.addWidget(self.window, 1)
        self.ranges = Segmented([(k, k) for k, _ in RANGES],
                                tooltips={k: f"Show the last {k}  (Alt+{i + 1})" for i, (k, _) in enumerate(RANGES)})
        lay.addWidget(self.ranges)
        self.custom = QPushButton("Custom")
        self.custom.setProperty("kind", "ghost")
        self.custom.setIcon(icons.icon("calendar"))
        self.custom.setIconSize(QSize(14, 14))
        self.custom.setCheckable(True)
        self.custom.setToolTip("Choose an exact time window (Sarajevo time)")
        self.custom.setCursor(Qt.CursorShape.PointingHandCursor)
        lay.addWidget(self.custom)
        div = QFrame()
        div.setFixedSize(1, 20)
        div.setStyleSheet(f"background: {C.LINE2};")
        lay.addWidget(div)
        self.mode = Segmented([("manager", "Manager"), ("engineer", "Engineer")],
                              tooltips={"manager": "Large, simple status  (Ctrl+M)",
                                        "engineer": "Full detail  (Ctrl+M)"})
        lay.addWidget(self.mode)

    def compact(self, level: int) -> None:
        self.level = level
        self.custom.setText("" if level >= 2 else tr(self.lang, "Custom"))
        self.custom.setAccessibleName(tr(self.lang, "Custom time range"))

    def retranslate(self, lang: str) -> None:
        self.lang = lang
        self.custom.setToolTip(tr(lang, "Choose an exact time window (Sarajevo time)"))
        self.ranges.set_labels({}, {k: tr(lang, "Show the last {k}  (Alt+{n})", k=k, n=i + 1)
                                    for i, (k, _) in enumerate(RANGES)})
        self.mode.set_labels({"manager": tr(lang, "Manager"), "engineer": tr(lang, "Engineer")},
                             {"manager": tr(lang, "Large, simple status  (Ctrl+M)"),
                              "engineer": tr(lang, "Full detail  (Ctrl+M)")})
        self.compact(self.level)
        if self.key:
            self.set_page(self.key)

    def set_page(self, key: str) -> None:
        self.key = key
        text, ic = PAGES.get(key, (key.capitalize(), "overview"))
        self.title.setText(tr(self.lang, text))
        self.icon.setPixmap(icons.icon(ic, C.INK2).pixmap(QSize(18, 18), self.devicePixelRatioF()))


# ---------------------------------------------------------------- dialogs

@dataclass
class Command:
    title: str
    group: str
    icon: str
    run: Callable[[], None]
    shortcut: str = ""
    keywords: str = ""


def match(query: str, text: str) -> int | None:
    """Fuzzy score (higher is better) or None. Prefix and word-start matches rank first."""
    q = query.strip().lower()
    t = text.lower()
    if not q:
        return 0
    if t.startswith(q):
        return 1000 - len(t)
    idx = t.find(q)
    if idx >= 0:
        bonus = 300 if t[idx - 1] in " -/·" else 150
        return bonus - idx
    pos, score, last = 0, 0, -2
    for ch in q:
        if ch == " ":
            continue
        k = t.find(ch, pos)
        if k < 0:
            return None
        score += 6 if k == last + 1 else 1
        last, pos = k, k + 1
    return score


class _PaletteDelegate(QStyledItemDelegate):
    def paint(self, p: QPainter, opt: QStyleOptionViewItem, index) -> None:
        cmd: Command = index.data(Qt.ItemDataRole.UserRole)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(opt.rect).adjusted(4, 1, -4, -1)
        if opt.state & QStyle.StateFlag.State_Selected:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(C.BG4))
            p.drawRoundedRect(r, 6, 6)
        elif opt.state & QStyle.StateFlag.State_MouseOver:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(C.BG3))
            p.drawRoundedRect(r, 6, 6)
        icons.paint(p, cmd.icon, QRectF(r.left() + 10, r.center().y() - 8, 16, 16), C.INK2)
        p.setFont(font(13))
        p.setPen(QColor(C.INK))
        sw = 0
        if cmd.shortcut:
            f = font(11, QFont.Weight.DemiBold)
            fm = QFontMetrics(f)
            sw = fm.horizontalAdvance(cmd.shortcut) + 12
            kr = QRectF(r.right() - sw - 10, r.center().y() - 9, sw, 18)
            p.setPen(QPen(QColor(C.LINE2), 1))
            p.setBrush(QColor(C.BG1))
            p.drawRoundedRect(kr, 4, 4)
            p.setFont(f)
            p.setPen(QColor(C.INK3))
            p.drawText(kr, Qt.AlignmentFlag.AlignCenter, cmd.shortcut)
        gf = font(12)
        gw = QFontMetrics(gf).horizontalAdvance(cmd.group) + 10
        p.setFont(gf)
        p.setPen(QColor(C.INK3))
        p.drawText(QRectF(r.right() - sw - 18 - gw, r.top(), gw, r.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, cmd.group)
        p.setFont(font(13))
        p.setPen(QColor(C.INK))
        tw = r.width() - 40 - sw - gw - 30
        p.drawText(QRectF(r.left() + 36, r.top(), tw, r.height()), Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(cmd.title, Qt.TextElideMode.ElideRight, int(tw)))
        p.restore()

    def sizeHint(self, opt, index) -> QSize:  # noqa: N802
        return QSize(400, 36)


class CommandPalette(QDialog):
    """Ctrl+K: type to filter, Up/Down to move, Enter to run, Esc to close."""

    def __init__(self, commands: list[Command], parent: QWidget | None = None, lang: str = "en"):
        super().__init__(parent, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setModal(True)
        self.commands = commands
        self.setFixedWidth(600)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        box = QFrame()
        box.setObjectName("palette")
        box.setStyleSheet(f"#palette {{ background: {C.BG3}; border: 1px solid {C.LINE2}; border-radius: 12px; }}")
        outer.addWidget(box)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        self.input = QLineEdit()
        self.input.setPlaceholderText(tr(lang, "Go to a page, change range, report a problem…"))
        self.input.addAction(icons.icon("search", C.INK3), QLineEdit.ActionPosition.LeadingPosition)
        self.input.setStyleSheet(f"QLineEdit {{ font-size: 15px; padding: 8px 8px; background: {C.BG2};"
                                 f" border: 1px solid {C.LINE}; border-radius: 8px; }}")
        self.input.textChanged.connect(self._filter)
        self.input.installEventFilter(self)
        lay.addWidget(self.input)
        self.list = QListWidget()
        self.list.setItemDelegate(_PaletteDelegate(self.list))
        self.list.setMouseTracking(True)
        self.list.setStyleSheet("QListWidget { background: transparent; border: none; }")
        self.list.setFixedHeight(36 * 9 + 6)
        self.list.itemActivated.connect(self._run_item)
        self.list.itemClicked.connect(self._run_item)
        lay.addWidget(self.list)
        foot = label(tr(lang, "↑ ↓ to move   ·   Enter to run   ·   Esc to close"), "faint")
        foot.setContentsMargins(8, 0, 0, 2)
        lay.addWidget(foot)
        self._filter("")

    def visible_titles(self) -> list[str]:
        return [self.list.item(i).data(Qt.ItemDataRole.UserRole).title for i in range(self.list.count())]

    def _filter(self, text: str) -> None:
        scored = []
        for i, c in enumerate(self.commands):
            s = match(text, c.title)
            if s is None and c.keywords:
                s2 = match(text, c.keywords)
                s = None if s2 is None else s2 - 50
            if s is None and text:
                s3 = match(text, c.group + " " + c.title)
                s = None if s3 is None else s3 - 80
            if s is not None:
                scored.append((-s if text else 0, i, c))
        scored.sort(key=lambda x: (x[0], x[1]))
        self.list.clear()
        for _, _, c in scored:
            it = QListWidgetItem(c.title)
            it.setData(Qt.ItemDataRole.UserRole, c)
            self.list.addItem(it)
        if self.list.count():
            self.list.setCurrentRow(0)

    def eventFilter(self, obj, ev):  # noqa: N802
        if obj is self.input and ev.type() == QEvent.Type.KeyPress:
            k = ev.key()
            if k in (Qt.Key.Key_Down, Qt.Key.Key_Up, Qt.Key.Key_PageDown, Qt.Key.Key_PageUp):
                n = self.list.count()
                if n:
                    step = {Qt.Key.Key_Down: 1, Qt.Key.Key_Up: -1, Qt.Key.Key_PageDown: 8,
                            Qt.Key.Key_PageUp: -8}[k]
                    self.list.setCurrentRow(max(0, min(n - 1, self.list.currentRow() + step)))
                return True
            if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                it = self.list.currentItem()
                if it is not None:
                    self._run_item(it)
                return True
        return False

    def _run_item(self, item: QListWidgetItem) -> None:
        cmd: Command = item.data(Qt.ItemDataRole.UserRole)
        self.accept()
        cmd.run()

    def popup(self, anchor: QWidget) -> None:
        self.input.clear()
        self._filter("")
        g = anchor.geometry()
        top = anchor.mapToGlobal(anchor.rect().topLeft())
        self.adjustSize()
        self.move(top.x() + (g.width() - self.width()) // 2, top.y() + max(60, g.height() // 7))
        self.open()
        self.input.setFocus()


class RangeDialog(QDialog):
    """Pick an exact window in Sarajevo wall-clock time."""

    def __init__(self, start_ms: int, end_ms: int, now_ms: int, parent: QWidget | None = None,
                 lang: str = "en"):
        super().__init__(parent)
        self._lang = lang
        self.setWindowTitle(tr(lang, "Custom time range"))
        self.setMinimumWidth(420)
        self._now = now_ms
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)
        lay.addWidget(label(tr(lang, "Custom time range"), "h2"))
        lay.addWidget(label(tr(lang, "Times are Sarajevo local time (Europe/Sarajevo)."), "faint"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        self.start = QDateTimeEdit(_qdt(start_ms))
        self.end = QDateTimeEdit(_qdt(end_ms))
        for w in (self.start, self.end):
            w.setDisplayFormat("dd MMM yyyy   HH:mm")
            w.setCalendarPopup(True)
        grid.addWidget(label(tr(lang, "From"), "muted"), 0, 0)
        grid.addWidget(self.start, 0, 1)
        grid.addWidget(label(tr(lang, "To"), "muted"), 1, 0)
        grid.addWidget(self.end, 1, 1)
        lay.addLayout(grid)
        quick = QHBoxLayout()
        for text, fn in (("Today", self._today), ("Yesterday", self._yesterday), ("Last 2 hours", self._two_h)):
            b = QPushButton(tr(lang, text))
            b.setProperty("kind", "ghost")
            b.clicked.connect(fn)
            quick.addWidget(b)
        quick.addStretch(1)
        lay.addLayout(quick)
        self.error = label("", "faint")
        self.error.setStyleSheet(f"color: {C.BAD};")
        lay.addWidget(self.error)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Apply)
        apply_btn = bb.button(QDialogButtonBox.StandardButton.Apply)
        apply_btn.setText(tr(lang, "Apply"))
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText(tr(lang, "Cancel"))
        apply_btn.setProperty("kind", "primary")
        apply_btn.clicked.connect(self._apply)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _set(self, a: int, b: int) -> None:
        self.start.setDateTime(_qdt(a))
        self.end.setDateTime(_qdt(b))

    def _today(self) -> None:
        from app.timeutil import midnight
        self._set(midnight(self._now), self._now)

    def _yesterday(self) -> None:
        from app.timeutil import midnight
        self._set(midnight(self._now, -1), midnight(self._now))

    def _two_h(self) -> None:
        self._set(self._now - 7_200_000, self._now)

    def values(self) -> tuple[int, int]:
        return sarajevo_ms(self.start.dateTime()), sarajevo_ms(self.end.dateTime())

    def _apply(self) -> None:
        a, b = self.values()
        if b <= a:
            self.error.setText(tr(self._lang, "The end must be after the start."))
            return
        if a > self._now:
            self.error.setText(tr(self._lang, "The window starts in the future."))
            return
        self.accept()


class ShortcutsDialog(QDialog):
    def __init__(self, rows: list[tuple[str, str]], parent: QWidget | None = None, lang: str = "en"):
        super().__init__(parent)
        self.setWindowTitle(tr(lang, "Keyboard shortcuts"))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.addWidget(label(tr(lang, "Keyboard shortcuts"), "h2"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(6)
        half = (len(rows) + 1) // 2
        for i, (keys, what) in enumerate(rows):
            col = 0 if i < half else 2
            k = QLabel(keys)
            k.setStyleSheet(f"color: {C.INK}; background: {C.BG0}; border: 1px solid {C.LINE2};"
                            "border-radius: 4px; padding: 1px 6px; font-size: 12px;")
            grid.addWidget(k, i % half, col, Qt.AlignmentFlag.AlignLeft)
            grid.addWidget(label(what, "muted"), i % half, col + 1)
        lay.addLayout(grid)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.button(QDialogButtonBox.StandardButton.Close).setText(tr(lang, "Close"))
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)


class _Placeholder(QWidget):
    def __init__(self, key: str, lang: str = "en"):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 24, 24, 24)
        lay.addStretch(1)
        t = label(tr(lang, "{page} is not available in this build",
                     page=tr(lang, PAGES.get(key, (key, ""))[0])), "h2")
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(t)
        lay.addStretch(2)


# ---------------------------------------------------------------- shell

class Shell(QMainWindow):
    """Main window. See module docstring for the contract."""

    def __init__(self, action: Action, parent: QWidget | None = None):
        super().__init__(parent)
        self._action = action
        self.view: dict = {}
        self.pages: dict[str, QWidget] = {}
        self.current_key: str = ""
        self.setWindowTitle(f"VERA · {DEFAULT_SITE} · {CITY}")
        self.setMinimumSize(*MIN_SIZE)  # fits a 1920x1080 display at 200% scaling
        self.resize(1366, 768)
        self._narrow: bool | None = None
        self._level: int | None = None
        self.lang = "en"

        central = QWidget()
        central.setObjectName("central")
        central.setStyleSheet(f"#central {{ background: {C.BG1}; }}")
        h = QHBoxLayout(central)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        self.sidebar = Sidebar()
        h.addWidget(self.sidebar)
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        self.topbar = TopBar(self)
        self.subbar = SubBar()
        self.stack = QStackedWidget()
        right.addWidget(self.topbar)
        right.addWidget(self.subbar)
        right.addWidget(self.stack, 1)
        h.addLayout(right, 1)
        self.setCentralWidget(central)

        self.sidebar.navigate.connect(self._request_page)
        self.sidebar.toggled.connect(lambda _c: self._apply_width())
        self.topbar.site.clicked.connect(lambda: self._request_page("settings"))
        self.topbar.search.clicked.connect(self.open_palette)
        self.topbar.export.clicked.connect(lambda: self._send("export", {}))
        self.topbar.report.clicked.connect(lambda: self._send("report", {}))
        self.topbar.recording.clicked.connect(self._recording_menu)
        self.topbar.paused.clicked.connect(lambda: self._send("pause", {}))
        self.subbar.ranges.clicked.connect(self._range_preset)
        self.subbar.custom.clicked.connect(self.open_custom_range)
        self.subbar.mode.clicked.connect(lambda m: self._send("mode", {"mode": m}))

        self._clock = QTimer(self)
        self._clock.timeout.connect(self._tick)
        self._clock.start(1000)
        self._tick()
        self.shortcuts: list[tuple[str, str]] = []
        self._install_shortcuts()
        self.palette_dialog: CommandPalette | None = None
        self.subbar.mode.set_current(None)
        self._apply_width()

    # -- contract
    def set_page(self, key: str, widget: QWidget) -> None:
        old = self.pages.get(key)
        if old is not None and old is not widget:
            self.stack.removeWidget(old)
            old.deleteLater()
        self.pages[key] = widget
        if self.stack.indexOf(widget) < 0:
            self.stack.addWidget(widget)
        if key == self.current_key:
            self.stack.setCurrentWidget(widget)
            self._refresh_child()

    def navigate(self, key: str) -> None:
        widget = self.pages.get(key)
        if widget is None:
            widget = _Placeholder(key, self.lang)
            self.pages[key] = widget
            self.stack.addWidget(widget)
        self.current_key = key
        self.stack.setCurrentWidget(widget)
        self.sidebar.set_current(key)
        self.subbar.set_page(key)
        self._refresh_child()

    def refresh(self, view: dict) -> None:
        self.view = view or {}
        self._update_chrome()
        self._refresh_child()

    # -- helpers for the lead
    def toggle_sidebar(self) -> None:
        self.sidebar.set_collapsed(not self.sidebar.collapsed)
        self._apply_width()

    def commands(self) -> list[Command]:
        """Palette commands in the current language. English words stay searchable as keywords."""
        lang = self.lang

        def t(text: str, **fmt) -> str:
            return tr(lang, text, **fmt)

        def cmd(title: str, group: str, icon_name: str, run, shortcut: str = "", keywords: str = "",
                **fmt) -> Command:
            english = tr("en", title, **fmt)
            return Command(t(title, **fmt), t(group), icon_name, run, shortcut,
                           (english + " " + keywords).strip() if lang != "en" else keywords)

        cmds = [cmd("Go to {page}", "Navigate", ic, (lambda k=key: self._request_page(k)),
                    self._page_shortcut(key), f"{lbl} {key}", page=t(lbl)) for key, (lbl, ic) in PAGES.items()]
        cmds += [cmd("Show last {k}", "Time range", "clock", (lambda k=k: self._range_preset(k)),
                     f"Alt+{i + 1}", k=k) for i, (k, _) in enumerate(RANGES)]
        cmds += [
            cmd("Custom time range…", "Time range", "calendar", self.open_custom_range),
            cmd("Report a problem", "Action", "flag", lambda: self._send("report", {}), "Ctrl+Shift+R",
                "staff issue complaint"),
            cmd("Export data", "Action", "export", lambda: self._send("export", {}), "Ctrl+E", "save csv pdf"),
            cmd("Today's summary", "Action", "today", lambda: self._send("today", {}), "Ctrl+T"),
            cmd("Run diagnostics", "Action", "health", lambda: self._send("diagnostics", {}), "",
                "self test check"),
            cmd("Manager mode", "View", "manager", lambda: self._send("mode", {"mode": "manager"}), "Ctrl+M",
                "simple large"),
            cmd("Engineer mode", "View", "terminal", lambda: self._send("mode", {"mode": "engineer"}), "Ctrl+M",
                "detail technical"),
            cmd("Start recording", "Recording", "record", lambda: self._send("start", {})),
            cmd("Stop recording", "Recording", "stop", lambda: self._send("stop", {})),
            cmd(PAUSE_LABEL, "View", "pause", lambda: self._send("pause", {}), "",
                "freeze screen resume display recording continues"),
            cmd("Toggle sidebar", "View", "sidebar", self.toggle_sidebar, "Ctrl+B"),
            cmd("Keyboard shortcuts", "Help", "keyboard", self.show_shortcuts, "Ctrl+/"),
        ]
        return cmds

    def open_palette(self) -> CommandPalette:
        if self.palette_dialog is None:
            self.palette_dialog = CommandPalette(self.commands(), self, self.lang)
        self.palette_dialog.popup(self)
        return self.palette_dialog

    def open_custom_range(self) -> RangeDialog:
        now = self.view.get("now_ms") or utc_ms()
        start = self.view.get("start_ms") or now - 3_600_000
        end = self.view.get("end_ms") or now
        dlg = RangeDialog(int(start), int(end), int(now), self, self.lang)

        def done(result: int) -> None:
            if result == QDialog.DialogCode.Accepted:
                a, b = dlg.values()
                self._send("range", {"start_ms": a, "end_ms": b})
            self._update_chrome()
        dlg.finished.connect(done)
        dlg.open()
        return dlg

    def show_shortcuts(self) -> ShortcutsDialog:
        rows = [(seq, tr(self.lang, what, **{k: tr(self.lang, v) if k == "page" else v for k, v in fmt.items()}))
                for seq, what, fmt in self._shortcut_spec]
        dlg = ShortcutsDialog(rows, self, self.lang)
        dlg.open()
        return dlg

    # -- internals
    def _send(self, name: str, payload: dict) -> None:
        try:
            self._action(name, payload)
        except Exception:  # keep the window alive; the lead logs its own failures
            log.exception("action %s failed", name)

    def _request_page(self, key: str) -> None:
        self._send("navigate", {"page": key})

    def _range_preset(self, key: str) -> None:
        seconds = dict(RANGES).get(key)
        if seconds:
            self.subbar.ranges.set_current(key)
            self.subbar.custom.setChecked(False)
            self._send("range", {"seconds": seconds})

    def _page_shortcut(self, key: str) -> str:
        if key in PAGE_SHORTCUTS:
            return f"Ctrl+{PAGE_SHORTCUTS.index(key) + 1}"
        return {"settings": "Ctrl+,"}.get(key, "")

    def _install_shortcuts(self) -> None:
        self._shortcut_spec: list[tuple[str, str, dict]] = []

        def add(seq: str, what: str, fn: Callable[[], None], **fmt) -> None:
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(fn)
            self.shortcuts.append((seq, tr("en", what, **fmt)))
            self._shortcut_spec.append((seq, what, fmt))

        add("Ctrl+K", "Command palette", self.open_palette)
        for i, key in enumerate(PAGE_SHORTCUTS):
            add(f"Ctrl+{i + 1}", "{page}", lambda k=key: self._request_page(k), page=PAGES[key][0])
        add("Ctrl+,", "Settings", lambda: self._request_page("settings"))
        for i, (k, _) in enumerate(RANGES):
            add(f"Alt+{i + 1}", "Last {k}", lambda k=k: self._range_preset(k), k=k)
        add("Ctrl+Shift+R", "Report a problem", lambda: self._send("report", {}))
        add("Ctrl+E", "Export", lambda: self._send("export", {}))
        add("Ctrl+T", "Today's summary", lambda: self._send("today", {}))
        add("Ctrl+M", "Manager / engineer mode", self._toggle_mode)
        add("Ctrl+B", "Toggle sidebar", self.toggle_sidebar)
        add("Ctrl+/", "Keyboard shortcuts", self.show_shortcuts)

    def _toggle_mode(self) -> None:
        mode = "engineer" if self.view.get("mode") == "manager" else "manager"
        self._send("mode", {"mode": mode})

    def _recording_menu(self) -> None:
        m = QMenu(self)
        for a in self.recording_actions():
            if a is None:
                m.addSeparator()
                continue
            text, icon_name, color, enabled, name = a
            act = m.addAction(icons.icon(icon_name, color, color), text)
            act.setEnabled(enabled)
            act.triggered.connect(lambda _=False, n=name: self._send(n, {}))
        b = self.topbar.recording
        m.popup(b.mapToGlobal(b.rect().bottomLeft()))
        self._menu = m

    def recording_actions(self) -> list[tuple[str, str, str, bool, str] | None]:
        """(label, icon, colour, enabled, action) rows of the recording menu; None is a separator.

        'pause' only freezes what the screen shows. Recording keeps running, so it is never
        labelled as pausing the recording.
        """
        rec, paused = self.view.get("recording"), self.view.get("paused")
        lang = self.lang
        return [
            (tr(lang, "Start recording"), "record", C.OK, not rec, "start"),
            (tr(lang, "Stop recording"), "stop", C.INK2, bool(rec), "stop"),
            None,
            (tr(lang, RESUME_LABEL if paused else PAUSE_LABEL), "play" if paused else "pause", C.INK2, True,
             "pause"),
            (tr(lang, "Run diagnostics"), "health", C.INK2, True, "diagnostics"),
        ]

    def _tick(self) -> None:
        self.topbar.clock.setText(local(utc_ms()).strftime("%H:%M:%S"))

    def _refresh_child(self) -> None:
        w = self.stack.currentWidget()
        if w is None or not self.view:
            return
        fn = getattr(w, "refresh", None)
        if callable(fn):
            try:
                fn(self.view)
            except Exception:
                log.exception("page %s failed to refresh", self.current_key)

    def _update_chrome(self) -> None:
        v = self.view
        lang = lang_of(v)
        if lang != self.lang:
            self._retranslate(lang)
        settings = v.get("settings") if isinstance(v.get("settings"), dict) else {}
        summary = v.get("summary") if isinstance(v.get("summary"), dict) else {}
        site = str(settings.get("site") or DEFAULT_SITE)
        self.topbar.site.setText(f"{site}  •  {CITY}")
        cond = summary.get("condition")
        self.topbar.condition.set(status_tr(lang, cond) if cond else tr(lang, "No data yet"),
                                  tone(cond) if cond else "idle")
        self.topbar.headline.setText(str(summary.get("headline") or ""))
        rec, paused = v.get("recording"), v.get("paused")
        sess = v.get("session_ms")
        if rec:  # 'paused' freezes the screen only; the recorder keeps running
            span = f" · {duration(sess)}" if sess is not None and self.topbar.level < 2 else ""
            text, tn = tr(lang, "Recording") + span, "ok"
        elif rec is False:
            text, tn = tr(lang, "Not recording"), "bad"
        else:
            text, tn = tr(lang, "Recording —"), "idle"
        self.topbar.recording.setText(text)
        col = {"ok": C.OK, "bad": C.BAD}.get(tn, C.INK3)
        self.topbar.recording.setIcon(icons.icon("record", col, col))
        self.topbar.recording.setAccessibleName(text)
        self.topbar.paused.setVisible(bool(paused))
        seconds = v.get("seconds")
        preset = next((k for k, s in RANGES if s == seconds), None)
        self.subbar.ranges.set_current(preset)
        self.subbar.custom.setChecked(preset is None and bool(v.get("start_ms")))
        a, b = v.get("start_ms"), v.get("end_ms")
        if a and b:
            same = local(a).date() == local(b).date()
            fmt = "%H:%M" if same else "%d %b %H:%M"
            self.subbar.window.setText(f"{local(a).strftime('%d %b' if same else fmt)}"
                                       f"{'  ' + local(a).strftime('%H:%M') if same else ''} – "
                                       f"{local(b).strftime('%H:%M' if same else fmt)}  Sarajevo")
        mode = v.get("mode")
        self.subbar.mode.set_current(mode if mode in ("manager", "engineer") else None)
        self.sidebar.update_view(v)

    def _retranslate(self, lang: str) -> None:
        """Switch every chrome string. Called when the view's language changes (settings['language'])."""
        self.lang = lang
        self.sidebar.retranslate(lang)
        self.topbar.retranslate(lang)
        self.subbar.retranslate(lang)
        if self.palette_dialog is not None:
            self.palette_dialog.deleteLater()
            self.palette_dialog = None

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._apply_width()

    def _apply_width(self) -> None:
        """Laptop first: slimmer sidebar below 1500 px, auto-collapsed rail below AUTO_COLLAPSE.

        The rail only changes by itself when the window crosses the threshold, so a manual
        Ctrl+B choice sticks until the next crossing.
        """
        w = self.width()
        self.sidebar.set_wide(Sidebar.WIDE if w >= 1500 else Sidebar.COMPACT)
        narrow = w < AUTO_COLLAPSE
        if narrow != self._narrow:
            self._narrow = narrow
            self.sidebar.set_collapsed(narrow)
        avail = w - self.sidebar.width()
        level = 0 if avail >= 1100 else 1 if avail >= 960 else 2
        if level != self._level:
            self._level = level
            self.topbar.compact(level)
            self.subbar.compact(level)
            if self.view:
                self._update_chrome()
        self.topbar.headline.setVisible(avail >= 1300)
