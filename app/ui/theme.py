"""VERA visual system: palette, typography, Qt-wide stylesheet and small primitives.

Public API
    apply(app)            style a QApplication (Fusion + palette + stylesheet + font)
    C                     colour constants (board palette)
    tone(text) -> str     'ok' | 'warn' | 'bad' | 'idle' from a status string
    tone_color(tone)      QColor for a tone
    fmt_ms / fmt_pct / fmt_value / ago   display formatting, '—' for missing
    Pill, ElidedLabel, FitLabel (shrinks to fit), ClampLabel (max lines), Card, Sparkline,
    section_label, label, hline   primitives
    ensure_fonts()        loads Segoe UI / Consolas when the Qt platform has no fonts (offscreen)

Standard widgets are styled by the stylesheet; optional variants via
``widget.setProperty("kind", ...)``: QPushButton kind=primary|ghost|seg|danger,
QLabel kind=title|h2|section|muted|faint|mono|value, QFrame card=true.
"""
from __future__ import annotations

import math
import os
import tempfile
from pathlib import Path
from typing import Iterable, Sequence

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QFontMetrics, QFontMetricsF, QPainter, QPainterPath,
                           QPalette, QPen, QTextLayout, QTextOption)
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QProxyStyle, QSizePolicy, QStyle,
                               QStyleFactory,
                               QVBoxLayout, QWidget)

from app.timeutil import duration, local


class C:
    BG0 = "#080B11"
    BG1 = "#0B1018"
    BG2 = "#101620"
    BG3 = "#141C28"
    BG4 = "#192331"
    LINE = "#222D3C"
    LINE2 = "#354156"
    LINE3 = "#4A5870"
    INK = "#F2F5FA"
    INK2 = "#A4B0C2"
    INK3 = "#79899F"
    ETH = "#579DFF"
    WIFI = "#A78BFA"
    NET = "#4CC9D9"
    OK = "#36D399"
    WARN = "#F5B84B"
    BAD = "#FF626B"
    SELECT = "#1E3150"


FONT = "Segoe UI"
MONO = "Consolas"
PATH_COLOR = {"Ethernet": C.ETH, "Wi-Fi": C.WIFI, "Internet": C.NET}
TONE_COLOR = {"ok": C.OK, "warn": C.WARN, "bad": C.BAD, "idle": C.INK3, "info": C.ETH}

# Vocabulary includes the strings app.history / app.model produce (Outside site, Local only, Observing,
# Unconfirmed, No reply, Not tested, Check results, WRONG_NETWORK, ...). Absence is never "bad".
_IDLE = ("unknown", "no data", "not measured", "unmeasured", "unverified", "unconfirmed", "waiting", "initial",
         "pending", "not configured", "not tested", "off-site", "offsite", "n/a", "—", "insufficient", "stopped",
         "paused", "gap", "disconnected", "disabled", "local only", "observing", "usb")
_BAD = ("no reply", "down", "outage", "offline", "fail", "critical", "unreachable", "lost", "no internet",
        "broken", "error", "timeout", "self_assigned", "self assigned", "no_gateway", "no gateway",
        "no_address", "no address")
_WARN = ("degrad", "slow", "warn", "partial", "unstable", "intermittent", "loss", "risk", "limited",
         "late", "elevated", "flap", "minor", "outside site", "different network", "wrong network",
         "wrong_network", "vpn", "check results")
_OK = ("ok", "healthy", "normal", "up", "online", "working", "good", "stable", "operational", "passed",
       "verified", "reachable", "replied", "success", "clear", "recording", "resolved", "recovered",
       "confirmed")


def tone(text: object) -> str:
    """Map a free-form status string to a tone. Unknown words stay neutral."""
    if text is None:
        return "idle"
    if isinstance(text, bool):
        return "ok" if text else "bad"
    t = str(text).strip().lower().replace("-", " ")
    if not t:
        return "idle"
    words = set(t.replace(",", " ").replace(".", " ").replace("_", " ").split())
    if any(k in t for k in _IDLE) and not t.startswith("partially verified"):
        return "idle"
    if any(k in t for k in _BAD):
        return "bad"
    if t.startswith("partially verified") or any(k in t for k in _WARN):
        return "warn"
    if words & set(_OK) or any(k in t for k in _OK if len(k) > 3):
        return "ok"
    return "idle"


def tone_color(name: str) -> QColor:
    return QColor(TONE_COLOR.get(name, C.INK3))


def mix(a: str | QColor, b: str | QColor, t: float) -> QColor:
    ca, cb = QColor(a), QColor(b)
    return QColor(round(ca.red() + (cb.red() - ca.red()) * t), round(ca.green() + (cb.green() - ca.green()) * t),
                  round(ca.blue() + (cb.blue() - ca.blue()) * t))


def alpha(color: str | QColor, a: float) -> QColor:
    c = QColor(color)
    c.setAlphaF(max(0.0, min(1.0, a)))
    return c


# ---------------------------------------------------------------- formatting

def _num(v) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


num = _num  # public: float or None for anything non-numeric


def fmt_ms(v, digits: int | None = None) -> str:
    f = _num(v)
    if f is None:
        return "—"
    if digits is None:
        digits = 1 if f < 100 else 0
    return f"{f:.{digits}f} ms"


def fmt_pct(v, digits: int = 1) -> str:
    f = _num(v)
    if f is None:
        return "—"
    if 99.99 < f < 100 and digits <= 2:
        digits = 3  # never round 99.995 up to a perfect-looking 100.00
    return f"{f:.{digits}f}%"


def fmt_value(v, unit: str = "", digits: int = 1) -> str:
    f = _num(v)
    if f is None:
        return "—" if v in (None, "") else str(v)
    text = f"{f:.0f}" if f == int(f) or abs(f) >= 100 else f"{f:.{digits}f}"
    return f"{text} {unit}".strip()


def ago(ms: int | None, now_ms: int | None) -> str:
    if ms is None or now_ms is None:
        return "—"
    d = now_ms - ms
    if d < 0:
        return "just now" if d > -5000 else local(ms).strftime("%d %b %H:%M")
    if d < 5000:
        return "just now"
    return f"{duration(d)} ago"


def clock(ms: int | None, seconds: bool = False) -> str:
    if ms is None:
        return "—"
    return local(ms).strftime("%H:%M:%S" if seconds else "%H:%M")


def when(ms: int | None, now_ms: int | None = None) -> str:
    """Compact Sarajevo time: HH:MM today, else 'dd Mon HH:MM'."""
    if ms is None:
        return "—"
    t = local(ms)
    if now_ms is not None and local(now_ms).date() == t.date():
        return t.strftime("%H:%M")
    return t.strftime("%d %b %H:%M")


# ---------------------------------------------------------------- fonts

def font(px: int = 13, weight: QFont.Weight = QFont.Weight.Normal, mono: bool = False) -> QFont:
    f = QFont(MONO if mono else FONT)
    f.setPixelSize(px)
    f.setWeight(weight)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


def caps_font(px: int = 11) -> QFont:
    f = font(px, QFont.Weight.DemiBold)
    f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.35)
    f.setCapitalization(QFont.Capitalization.AllUppercase)
    return f


# ---------------------------------------------------------------- stylesheet

_QSS = """
* { outline: 0; }
QWidget { color: @INK; }
QMainWindow, QDialog { background: @BG1; }
QToolTip { background: @BG4; color: @INK; border: 1px solid @LINE2; padding: 5px 8px; border-radius: 6px; }
QLabel { background: transparent; }
QLabel[kind="title"] { font-size: 22px; font-weight: 600; }
QLabel[kind="h2"] { font-size: 15px; font-weight: 600; }
QLabel[kind="h3"] { font-size: 13px; font-weight: 600; }
QLabel[kind="muted"] { color: @INK2; }
QLabel[kind="faint"] { color: @INK3; font-size: 12px; }
QLabel[kind="mono"] { font-family: Consolas; color: @INK2; }
QLabel[kind="value"] { font-size: 20px; font-weight: 600; }
QFrame[card="true"] { background: @BG2; border: 1px solid @LINE; border-radius: 10px; }
QFrame[inset="true"] { background: @BG1; border: 1px solid @LINE; border-radius: 8px; }
QFrame[hline="true"] { background: @LINE; border: none; max-height: 1px; min-height: 1px; }

QPushButton, QToolButton { background: @BG3; border: 1px solid @LINE2; border-radius: 7px;
    padding: 6px 12px; color: @INK; }
QPushButton:hover, QToolButton:hover { background: @BG4; border-color: @LINE3; }
QPushButton:pressed, QToolButton:pressed { background: @BG2; }
QPushButton:focus, QToolButton:focus { border-color: @ETH; }
QPushButton:disabled, QToolButton:disabled { color: @INK3; background: @BG2; border-color: @LINE; }
QPushButton:checked, QToolButton:checked { background: @BG4; border-color: @LINE3; }
QPushButton[kind="primary"] { background: @INK; color: @BG0; border: 1px solid @INK; font-weight: 600; }
QPushButton[kind="primary"]:hover { background: #FFFFFF; border-color: #FFFFFF; }
QPushButton[kind="primary"]:pressed { background: #D9DFE8; }
QPushButton[kind="primary"]:focus { border: 2px solid @ETH; padding: 5px 11px; }
QPushButton[kind="danger"] { background: #2A1418; color: #FFB3B7; border-color: #5A2329; }
QPushButton[kind="danger"]:hover { background: #351A1F; border-color: @BAD; }
QPushButton[kind="ghost"] { background: transparent; border-color: transparent; color: @INK2; }
QPushButton[kind="ghost"]:hover { background: @BG3; color: @INK; border-color: @LINE; }
QPushButton[kind="ghost"]:focus { border-color: @ETH; }
QPushButton[kind="seg"] { background: transparent; border: 1px solid transparent; border-radius: 6px;
    padding: 3px 9px; color: @INK2; font-size: 12px; font-weight: 600; }
QPushButton[kind="seg"]:hover { color: @INK; background: @BG3; }
QPushButton[kind="seg"]:checked { color: @INK; background: @BG4; border-color: @LINE2; }
QPushButton[kind="seg"]:focus { border-color: @ETH; }
QFrame[segbox="true"] { background: @BG0; border: 1px solid @LINE; border-radius: 8px; }

QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateTimeEdit, QDateEdit,
QTimeEdit { background: @BG0; border: 1px solid @LINE2; border-radius: 7px; padding: 5px 8px;
    selection-background-color: #2B4A7A; selection-color: @INK; }
QLineEdit:hover, QTextEdit:hover, QPlainTextEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover,
QComboBox:hover, QDateTimeEdit:hover, QDateEdit:hover, QTimeEdit:hover { border-color: @LINE3; }
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QComboBox:focus, QDateTimeEdit:focus, QDateEdit:focus, QTimeEdit:focus { border-color: @ETH; }
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled { color: @INK3; background: @BG2; }
QComboBox QAbstractItemView { background: @BG3; border: 1px solid @LINE2; selection-background-color: @BG4;
    selection-color: @INK; padding: 4px; }
QCalendarWidget QWidget { alternate-background-color: @BG3; }
QCalendarWidget QAbstractItemView { background: @BG2; selection-background-color: @SELECT; }
QCalendarWidget QToolButton { background: transparent; border: none; }

QMenu { background: @BG3; border: 1px solid @LINE2; border-radius: 8px; padding: 4px; }
QMenu::item { padding: 6px 24px 6px 12px; border-radius: 5px; background: transparent; }
QMenu::item:selected { background: @BG4; }
QMenu::item:disabled { color: @INK3; }
QMenu::separator { height: 1px; background: @LINE; margin: 4px 6px; }
QMenuBar { background: @BG1; }
QMenuBar::item:selected { background: @BG3; }

QTableView, QTreeView, QListView, QTableWidget, QTreeWidget, QListWidget {
    background: @BG2; alternate-background-color: #0E141D; border: 1px solid @LINE; border-radius: 8px;
    gridline-color: @LINE; selection-background-color: @SELECT; selection-color: @INK; }
QTableView::item, QTreeView::item, QListView::item { padding: 4px 6px; }
QTableView::item:hover, QTreeView::item:hover, QListView::item:hover { background: @BG3; }
QTableView::item:selected, QTreeView::item:selected, QListView::item:selected { background: @SELECT; }
QHeaderView { background: transparent; }
QHeaderView::section { background: @BG2; color: @INK3; border: none; border-bottom: 1px solid @LINE;
    border-right: 1px solid @LINE; padding: 6px 8px; font-weight: 600; font-size: 12px; }
QHeaderView::section:hover { color: @INK; }
QTableCornerButton::section { background: @BG2; border: none; }

QScrollArea { background: transparent; border: none; }
QScrollBar:vertical { background: transparent; width: 11px; margin: 2px 2px 2px 1px; }
QScrollBar:horizontal { background: transparent; height: 11px; margin: 1px 2px 2px 2px; }
QScrollBar::handle:vertical { background: @LINE2; border-radius: 4px; min-height: 32px; }
QScrollBar::handle:horizontal { background: @LINE2; border-radius: 4px; min-width: 32px; }
QScrollBar::handle:hover { background: @LINE3; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; border: none; background: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

QTabWidget::pane { border: 1px solid @LINE; border-radius: 8px; top: -1px; background: @BG2; }
QTabBar { qproperty-drawBase: 0; }
QTabBar::tab { background: transparent; color: @INK2; padding: 7px 14px; border: none;
    border-bottom: 2px solid transparent; }
QTabBar::tab:hover { color: @INK; }
QTabBar::tab:selected { color: @INK; border-bottom-color: @INK; }

QGroupBox { border: 1px solid @LINE; border-radius: 8px; margin-top: 16px; padding: 10px 8px 8px 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: @INK2; font-weight: 600; }
QProgressBar { background: @BG0; border: 1px solid @LINE; border-radius: 5px; text-align: center;
    color: transparent; min-height: 8px; max-height: 8px; }
QProgressBar::chunk { background: @ETH; border-radius: 4px; }
QSplitter::handle { background: @LINE; }
QSplitter::handle:horizontal { width: 1px; }
QSplitter::handle:vertical { height: 1px; }
QSlider::groove:horizontal { height: 4px; background: @LINE2; border-radius: 2px; }
QSlider::sub-page:horizontal { background: @ETH; border-radius: 2px; }
QSlider::handle:horizontal { background: @INK; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }
QCheckBox, QRadioButton { spacing: 8px; background: transparent; }
QAbstractSpinBox, QDateTimeEdit { padding-right: 22px; }
QAbstractSpinBox::up-button, QDateTimeEdit::up-button { subcontrol-origin: border; subcontrol-position: top right;
    width: 20px; border: none; border-top-right-radius: 7px; background: transparent; }
QAbstractSpinBox::down-button, QDateTimeEdit::down-button { subcontrol-origin: border;
    subcontrol-position: bottom right; width: 20px; border: none; border-bottom-right-radius: 7px;
    background: transparent; }
QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover { background: @BG3; }
QAbstractSpinBox::up-arrow, QDateTimeEdit::up-arrow { image: url(@ARROW_UP); width: 9px; height: 9px; }
QAbstractSpinBox::down-arrow, QDateTimeEdit::down-arrow { image: url(@ARROW_DOWN); width: 9px; height: 9px; }
QAbstractSpinBox::up-arrow:disabled, QAbstractSpinBox::down-arrow:disabled { image: none; }
QDateTimeEdit::drop-down { subcontrol-origin: border; subcontrol-position: center right; width: 20px;
    border: none; }
QDateTimeEdit::down-arrow { image: url(@ARROW_DOWN); }
QStatusBar { background: @BG0; color: @INK3; border-top: 1px solid @LINE; }
QDialogButtonBox QPushButton { min-width: 72px; }
"""


_ARROW = ('<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 12 12">'
          '<path d="{d}" fill="none" stroke="{c}" stroke-width="1.6" stroke-linecap="round" '
          'stroke-linejoin="round"/></svg>')


def _assets() -> dict[str, str]:
    """Tiny vector arrow glyphs for spin boxes (QSS needs files). Written once to the temp dir."""
    folder = Path(tempfile.gettempdir()) / "vera-theme-1"
    out = {}
    for name, d in (("ARROW_UP", "M3 7.5 L6 4.5 L9 7.5"), ("ARROW_DOWN", "M3 4.5 L6 7.5 L9 4.5")):
        path = folder / f"{name.lower()}.svg"
        try:
            if not path.exists():
                folder.mkdir(parents=True, exist_ok=True)
                path.write_text(_ARROW.format(d=d, c=C.INK2), encoding="utf-8")
            out[name] = path.as_posix()
        except OSError:
            out[name] = ""
    return out


def stylesheet() -> str:
    names = sorted((k for k in vars(C) if k.isupper()), key=len, reverse=True)
    qss = _QSS
    for k, v in _assets().items():
        qss = qss.replace("url(@" + k + ")", f"url({v})" if v else "none")
    for k in names:
        qss = qss.replace("@" + k, getattr(C, k))
    return qss


def palette() -> QPalette:
    p = QPalette()
    roles = {
        QPalette.ColorRole.Window: C.BG1, QPalette.ColorRole.WindowText: C.INK,
        QPalette.ColorRole.Base: C.BG0, QPalette.ColorRole.AlternateBase: C.BG3,
        QPalette.ColorRole.Text: C.INK, QPalette.ColorRole.Button: C.BG3,
        QPalette.ColorRole.ButtonText: C.INK, QPalette.ColorRole.BrightText: "#FFFFFF",
        QPalette.ColorRole.Highlight: "#2B4A7A", QPalette.ColorRole.HighlightedText: C.INK,
        QPalette.ColorRole.ToolTipBase: C.BG4, QPalette.ColorRole.ToolTipText: C.INK,
        QPalette.ColorRole.PlaceholderText: C.INK3, QPalette.ColorRole.Link: C.NET,
        QPalette.ColorRole.LinkVisited: C.WIFI, QPalette.ColorRole.Light: C.LINE3,
        QPalette.ColorRole.Midlight: C.LINE2, QPalette.ColorRole.Mid: C.LINE,
        QPalette.ColorRole.Dark: C.BG0, QPalette.ColorRole.Shadow: "#000000",
    }
    for role, col in roles.items():
        p.setColor(role, QColor(col))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText):
        p.setColor(QPalette.ColorGroup.Disabled, role, QColor(C.INK3))
    return p


class VeraStyle(QProxyStyle):
    """Fusion with VERA check boxes and radio buttons (visible on dark surfaces, crisp at any DPI)."""

    def __init__(self):
        super().__init__(QStyleFactory.create("Fusion"))

    def drawPrimitive(self, element, option, painter, widget=None):  # noqa: N802
        pe = QStyle.PrimitiveElement
        if element not in (pe.PE_IndicatorCheckBox, pe.PE_IndicatorRadioButton, pe.PE_IndicatorItemViewItemCheck):
            return super().drawPrimitive(element, option, painter, widget)
        st = option.state
        on = bool(st & QStyle.StateFlag.State_On)
        partial = bool(st & QStyle.StateFlag.State_NoChange)
        enabled = bool(st & QStyle.StateFlag.State_Enabled)
        hover = bool(st & QStyle.StateFlag.State_MouseOver)
        focus = bool(st & QStyle.StateFlag.State_HasFocus)
        r = QRectF(option.rect)
        side = min(r.width(), r.height(), 16.0)
        box = QRectF(r.center().x() - side / 2, r.center().y() - side / 2, side, side).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        border = QColor(C.ETH if focus else C.LINE3 if hover else C.LINE2)
        fill = QColor(C.ETH if (on or partial) else C.BG0)
        if not enabled:
            border, fill = QColor(C.LINE), QColor(C.BG3 if (on or partial) else C.BG2)
        painter.setPen(QPen(fill if (on or partial) and enabled else border, 1))
        painter.setBrush(fill)
        if element == pe.PE_IndicatorRadioButton:
            painter.drawEllipse(box)
            if on:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(C.BG0 if enabled else C.INK3))
                painter.drawEllipse(box.center(), side * 0.2, side * 0.2)
        else:
            painter.drawRoundedRect(box, 4, 4)
            pen = QPen(QColor(C.BG0 if enabled else C.INK3), 1.8)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            if partial:
                painter.drawLine(QPointF(box.left() + side * 0.28, box.center().y()),
                                 QPointF(box.right() - side * 0.28, box.center().y()))
            elif on:
                path = QPainterPath(QPointF(box.left() + side * 0.25, box.top() + side * 0.52))
                path.lineTo(QPointF(box.left() + side * 0.43, box.top() + side * 0.70))
                path.lineTo(QPointF(box.left() + side * 0.76, box.top() + side * 0.33))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(path)
        painter.restore()


FONT_FILES = ("segoeui.ttf", "segoeuib.ttf", "seguisb.ttf", "segoeuii.ttf", "segoeuil.ttf",
              "consola.ttf", "consolab.ttf")


def ensure_fonts() -> int:
    """Load Segoe UI and Consolas when the platform exposes no fonts (offscreen/minimal Qt plugins).

    Without this, offscreen rendering draws every glyph as a square. Returns the number of files added.
    """
    if QFontDatabase.families():
        return 0
    folder = Path(os.environ.get("WINDIR") or os.environ.get("SystemRoot") or "C:/Windows") / "Fonts"
    added = 0
    for name in FONT_FILES:
        path = folder / name
        try:
            if path.is_file() and QFontDatabase.addApplicationFont(str(path)) >= 0:
                added += 1
        except OSError:
            continue
    return added


def apply(app: QApplication) -> None:
    """Apply the VERA theme to an application. Safe to call more than once."""
    ensure_fonts()
    app.setStyle(VeraStyle())
    app.setPalette(palette())
    app.setFont(font(13))
    app.setStyleSheet(stylesheet())
    app.setEffectEnabled(Qt.UIEffect.UI_AnimateCombo, False)


# ---------------------------------------------------------------- primitives

def label(text: str = "", kind: str | None = None, wrap: bool = False, parent: QWidget | None = None) -> QLabel:
    w = QLabel(text, parent)
    if kind:
        w.setProperty("kind", kind)
    w.setWordWrap(wrap)
    w.setTextFormat(Qt.TextFormat.PlainText)
    if wrap:
        w.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return w


def section_label(text: str, parent: QWidget | None = None) -> QLabel:
    w = QLabel(text, parent)
    w.setFont(caps_font(11))
    w.setStyleSheet(f"color: {C.INK3};")
    return w


def hline() -> QFrame:
    f = QFrame()
    f.setProperty("hline", True)
    f.setFixedHeight(1)
    return f


def repolish(w: QWidget) -> None:
    w.style().unpolish(w)
    w.style().polish(w)
    w.update()


class ElidedLabel(QLabel):
    """Single-line label that elides instead of growing; full text in the tooltip."""

    def __init__(self, text: str = "", parent: QWidget | None = None, mode=Qt.TextElideMode.ElideRight):
        super().__init__(parent)
        self._full = ""
        self._mode = mode
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 (Qt naming)
        text = "" if text is None else str(text)
        if text == self._full:
            return
        self._full = text
        super().setText(text)
        self.setToolTip(text if len(text) > 24 else "")
        self.update()

    def fullText(self) -> str:  # noqa: N802
        return self._full

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(16, super().minimumSizeHint().height())

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setFont(self.font())
        p.setPen(self.palette().color(self.foregroundRole()))
        r = self.contentsRect()
        text = self.fontMetrics().elidedText(self._full, self._mode, r.width())
        p.drawText(r, int(self.alignment()) | Qt.AlignmentFlag.AlignVCenter, text)


class FitLabel(QWidget):
    """Single-line value that steps its font size down to fit, and only then elides.

    Keeps a fixed height (that of the largest size) so neighbouring tiles stay aligned.
    """

    def __init__(self, text: str = "", px: int = 22, min_px: int = 13,
                 weight: QFont.Weight = QFont.Weight.DemiBold, parent: QWidget | None = None):
        super().__init__(parent)
        self._text = ""
        self._px, self._min, self._weight = px, min_px, weight
        self._color = QColor(C.INK)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(QFontMetrics(font(px, weight)).height())
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802
        text = "" if text is None else str(text)
        if text != self._text:
            self._text = text
            self.setAccessibleName(text)
            self.update()

    def fullText(self) -> str:  # noqa: N802
        return self._text

    def set_color(self, color: str | QColor) -> None:
        c = QColor(color)
        if c != self._color:
            self._color = c
            self.update()

    def color(self) -> QColor:
        return QColor(self._color)

    def fitted_px(self, width: int | None = None) -> int:
        """Largest pixel size between min_px and px at which the text fits the width."""
        width = self.width() if width is None else width
        for px in range(self._px, self._min - 1, -1):
            if QFontMetricsF(font(px, self._weight)).horizontalAdvance(self._text) <= width:
                return px
        return self._min

    def is_elided(self) -> bool:
        return QFontMetricsF(font(self._min, self._weight)).horizontalAdvance(self._text) > self.width()

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(24, self.height())

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(96, self.height())

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        f = font(self.fitted_px(), self._weight)
        p.setFont(f)
        p.setPen(self._color)
        fm = QFontMetricsF(f)
        text = fm.elidedText(self._text, Qt.TextElideMode.ElideRight, self.width())
        base = QFontMetricsF(font(self._px, self._weight))
        # share one baseline across sizes so a row of tiles reads as one line
        y = (self.height() - base.height()) / 2 + base.ascent()
        p.drawText(QPointF(0, y), text)
        self.setToolTip(self._text if text != self._text else "")


class ClampLabel(QWidget):
    """Word-wrapped text limited to max_lines with an ellipsis. Full text in the tooltip when cut."""

    clicked = Signal()

    def __init__(self, text: str = "", max_lines: int | None = 2, px: int = 13,
                 weight: QFont.Weight = QFont.Weight.Normal, color: str = C.INK2,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._text = ""
        self._max = max_lines
        self._color = QColor(color)
        self.setFont(font(px, weight))
        pol = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        pol.setHeightForWidth(True)
        self.setSizePolicy(pol)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802
        text = " ".join(str(text or "").split())
        if text != self._text:
            self._text = text
            self.setAccessibleName(text)
            self.updateGeometry()
            self.update()

    def text(self) -> str:
        return self._text

    def set_max_lines(self, n: int | None) -> None:
        if n != self._max:
            self._max = n
            self.updateGeometry()
            self.update()

    def max_lines(self) -> int | None:
        return self._max

    def _wrap(self, width: float) -> list[tuple[int, int]]:
        if not self._text or width <= 4:
            return [(0, len(self._text))] if self._text else []
        layout = QTextLayout(self._text, self.font())
        opt = QTextOption()
        opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(opt)
        out = []
        layout.beginLayout()
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            out.append((line.textStart(), line.textLength()))
        layout.endLayout()
        return out

    def line_count(self, width: int | None = None) -> int:
        return len(self._wrap(self.width() if width is None else width))

    def is_clamped(self, width: int | None = None) -> bool:
        return self._max is not None and self.line_count(width) > self._max

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        n = self.line_count(width)
        if self._max is not None:
            n = min(n, self._max)
        return max(1, n) * self.fontMetrics().lineSpacing() if self._text else 0

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(240, self.heightForWidth(240))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(60, self.fontMetrics().lineSpacing() if self._text else 0)

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()

    def paintEvent(self, _e) -> None:  # noqa: N802
        if not self._text:
            return
        p = QPainter(self)
        p.setFont(self.font())
        p.setPen(self._color)
        fm = self.fontMetrics()
        lines = self._wrap(self.width())
        shown = lines if self._max is None else lines[:self._max]
        cut = len(lines) > len(shown)
        for i, (start, length) in enumerate(shown):
            last = i == len(shown) - 1
            text = self._text[start:] if (cut and last) else self._text[start:start + length]
            if cut and last:
                text = fm.elidedText(text, Qt.TextElideMode.ElideRight, self.width())
            p.drawText(QPointF(0, i * fm.lineSpacing() + fm.ascent()), text.rstrip())
        self.setToolTip(self._text if cut else "")


class Pill(QWidget):
    """Status pill: tinted capsule with a dot. Text and tone come from data only."""

    def __init__(self, text: str = "", tone_name: str = "idle", parent: QWidget | None = None,
                 size: int = 12, dot: bool = True):
        super().__init__(parent)
        self._text = ""
        self._tone = "idle"
        self._dot = dot
        self.setFont(font(size, QFont.Weight.DemiBold))
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.set(text, tone_name)

    def set(self, text: str, tone_name: str | None = None) -> None:
        text = "" if text is None else str(text)
        tone_name = tone_name or tone(text)
        if text == self._text and tone_name == self._tone:
            return
        self._text, self._tone = text, tone_name
        self.setAccessibleName(text)
        self.updateGeometry()
        self.update()

    def text(self) -> str:
        return self._text

    def tone(self) -> str:
        return self._tone

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetrics(self.font())
        h = fm.height() + 8
        return QSize(fm.horizontalAdvance(self._text) + (h if self._dot else 0) + 12, h)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def paintEvent(self, _e) -> None:  # noqa: N802
        if not self._text:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        col = tone_color(self._tone)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(alpha(col, 0.32), 1))
        p.setBrush(alpha(col, 0.12))
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        x = 8.0
        if self._dot:
            d = 6.0
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawEllipse(QRectF(x, r.center().y() - d / 2, d, d))
            x += d + 6
        p.setPen(mix(col, C.INK, 0.35) if self._tone != "idle" else QColor(C.INK2))
        p.setFont(self.font())
        p.drawText(QRectF(x, 0, self.width() - x - 6, self.height()), Qt.AlignmentFlag.AlignVCenter, self._text)


class Card(QFrame):
    """Rounded surface with an optional header row (title, tag, right-side widgets)."""

    def __init__(self, title: str = "", parent: QWidget | None = None, padding: int = 16, spacing: int = 12):
        super().__init__(parent)
        self.setProperty("card", True)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(padding, padding - 2, padding, padding)
        self.body.setSpacing(spacing)
        self.header: QHBoxLayout | None = None
        self.title_label: QLabel | None = None
        if title:
            self.header = QHBoxLayout()
            self.header.setSpacing(8)
            self.title_label = label(title, "h3")
            self.header.addWidget(self.title_label)
            self.header.addStretch(1)
            self.body.addLayout(self.header)

    def add_header_widget(self, w: QWidget) -> None:
        if self.header is not None:
            self.header.addWidget(w)


class Sparkline(QWidget):
    """Gap-aware line: breaks on None values and on time gaps, never interpolates across them."""

    def __init__(self, color: str = C.ETH, parent: QWidget | None = None, height: int = 26):
        super().__init__(parent)
        self._points: list[tuple[int, float | None]] = []
        self._color = QColor(color)
        self._start: int | None = None
        self._end: int | None = None
        self._floor: float | None = 0.0
        self.setMinimumHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(height)

    def set_data(self, points: Iterable | None, start_ms: int | None = None, end_ms: int | None = None,
                 floor: float | None = 0.0) -> None:
        pts = []
        for item in points or ():
            try:
                t, v = item[0], item[1]
                pts.append((int(t), _num(v)))
            except (TypeError, ValueError, IndexError):
                continue
        pts.sort(key=lambda x: x[0])
        if pts == self._points and (start_ms, end_ms) == (self._start, self._end):
            return
        self._points, self._start, self._end, self._floor = pts, start_ms, end_ms, floor
        self.update()

    def last_value(self) -> float | None:
        return next((v for _, v in reversed(self._points) if v is not None), None)

    def has_points(self) -> bool:
        """True when the series has samples at all (even if every one is a gap)."""
        return bool(self._points)

    def has_data(self) -> bool:
        return any(v is not None for _, v in self._points)

    @staticmethod
    def segments(points: Sequence[tuple[int, float | None]]) -> list[list[tuple[int, float]]]:
        """Split into continuous runs. A time gap > 3x the median step also breaks the line."""
        steps = sorted(b[0] - a[0] for a, b in zip(points, points[1:]) if b[0] > a[0])
        limit = max(3 * steps[len(steps) // 2], 3000) if steps else None
        out: list[list[tuple[int, float]]] = []
        run: list[tuple[int, float]] = []
        prev_t = None
        for t, v in points:
            if v is None or (limit is not None and prev_t is not None and t - prev_t > limit):
                if run:
                    out.append(run)
                run = []
            if v is not None:
                run.append((t, v))
            prev_t = t
        if run:
            out.append(run)
        return out

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 3, -4, -3)
        segs = self.segments(self._points)
        vals = [v for s in segs for _, v in s]
        if not vals:
            pen = QPen(QColor(C.LINE2), 1, Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawLine(QPointF(r.left(), r.center().y()), QPointF(r.right(), r.center().y()))
            return
        t0 = self._start if self._start is not None else self._points[0][0]
        t1 = self._end if self._end is not None else self._points[-1][0]
        if t1 <= t0:
            t1 = t0 + 1
        lo = min(vals) if self._floor is None else min(self._floor, min(vals))
        hi = max(vals)
        if hi - lo < 1e-9:
            hi = lo + (abs(lo) * 0.1 or 1.0)
        hi += (hi - lo) * 0.12

        def pt(t, v):
            x = r.left() + (t - t0) / (t1 - t0) * r.width()
            y = r.bottom() - (v - lo) / (hi - lo) * r.height()
            return QPointF(max(r.left(), min(r.right(), x)), y)

        fill = alpha(self._color, 0.10)
        line = QPen(self._color, 1.4)
        line.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        line.setCapStyle(Qt.PenCapStyle.RoundCap)
        last = None
        for seg in segs:
            pts = [pt(t, v) for t, v in seg]
            if len(pts) == 1:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(self._color)
                p.drawEllipse(pts[0], 1.4, 1.4)
            else:
                path = QPainterPath(pts[0])
                for q in pts[1:]:
                    path.lineTo(q)
                area = QPainterPath(path)
                area.lineTo(pts[-1].x(), r.bottom())
                area.lineTo(pts[0].x(), r.bottom())
                area.closeSubpath()
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(fill)
                p.drawPath(area)
                p.setPen(line)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(path)
            last = pts[-1]
        if last is not None:
            p.setPen(QPen(QColor(C.BG2), 1.5))
            p.setBrush(self._color)
            p.drawEllipse(last, 2.6, 2.6)
