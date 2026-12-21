"""Analytics and Reliability pages (native PySide6, view contract).

All statistics come from app.reliability.analyze(), run through
action('work', {...}) so the UI thread never touches the database. Both pages
share one cached result per (range, trading hours); a live range is bucketed so
a rolling window is recomputed at most once a minute (longer for long ranges).
"""
from __future__ import annotations

import math
import time
import weakref
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QComboBox, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QPushButton, QSizePolicy, QToolTip,
                               QVBoxLayout, QWidget)

from shiboken6 import isValid

from app.model import PATHS
from app.reliability import HEAT_METRICS, analyze
from app.timeutil import DAY, MINUTE
from app.ui.common import Page, Table, button, panel
from app.ui.theme import C, alpha, font, label, mix

HOUR = 3_600_000
DASH = "—"

# ----------------------------------------------------------------- text (English, Bosnian)
T = {
    "en": {
        "analytics": "Analytics", "reliability": "Reliability",
        "analytics_hint": "Interval-weighted statistics for every recorded check in the selected range. "
                          "Internet figures exclude time on a different network; local checks are shown separately.",
        "reliability_hint": "When the restaurant was affected: trading periods, weekday and hour patterns, "
                            "daily reliability, usual-range comparisons, DNS, Wi-Fi and Ethernet.",
        "all_paths": "All paths", "all_checks": "All checks", "internet": "Internet",
        "local": "Local checks", "recalc": "Recalculate", "computing": "Calculating statistics…",
        "computed": "Calculated in {s} from {n} minute summaries",
        "waiting": "Waiting for a selected range.",
        "empty": "No recorded checks in this range yet. Statistics appear once the first minute is summarised.",
        "error": "Statistics could not be calculated: {e}",
        "series": "Checks and endpoints", "series_hint": "Availability = up ÷ observed time. Coverage = observed ÷ range. "
                  "Percentiles are of 1-minute mean latencies for the whole range.",
        "raw": "Exact latency, recent subset", "raw_hint": "Exact percentiles and jitter (mean change between consecutive replies) "
               "from raw samples, {span}.",
        "durations": "Interruption length", "durations_hint": "Each interruption is a run of adjacent minutes with failed verified checks.",
        "correlation": "Both paths at once", "conditional": "Same-path context",
        "basis": "Data basis", "charts": "Timeline",
        "path": "Path", "check": "Check", "target": "Target", "availability": "Availability",
        "coverage": "Coverage", "downtime": "Downtime", "degraded": "Degraded", "interruptions": "Interruptions",
        "longest": "Longest", "mtbi": "MTBI / MTTR", "loss": "Loss", "samples": "Samples", "jitter": "Jitter",
        "unknown": "Unknown", "either": "Either path",
        "trading": "Trading hours {h}", "trading_split": "Trading hours against the rest of the day",
        "periods": "Busy periods", "period": "Period", "hours": "Hours",
        "heat": "Weekday and hour", "heat_hint": "Sarajevo time. Hatched cells were observed for less than 80% of their time; empty cells were not observed.",
        "daily": "Daily reliability", "daily_hint": "Internet availability per Sarajevo day (bars from the lowest day to 100%).",
        "baselines": "Compared with usual", "baselines_hint": "Current median against the same hours on up to 7 earlier days "
                     "(7-day window: the week before). Robust z = (current − usual) ÷ (1.4826 × MAD); |z| ≥ 3 is flagged. "
                     "EWMA: 15-minute half-life. No forecast is made.",
        "series_col": "Series", "window": "Window", "current": "Current", "usual": "Usual", "spread": "MAD",
        "z": "Robust z", "indicator": "Indicator", "ewma": "EWMA",
        "dns": "DNS resolvers", "wifi": "Wi-Fi", "ethernet": "Ethernet", "resolver": "Resolver",
        "success": "Success", "failures": "Failures", "ap": "Access point", "quality": "Quality",
        "aps_hint": "Access points seen in the recent raw subset ({span}).",
        "roams": "Roams", "link_changes": "Link changes", "errors": "Interface errors",
        "gw_loss": "Gateway loss", "issue_rate": "Issue minutes",
        "not_shown": "Not shown", "observed": "observed",
        "no_ap": "No access-point identity recorded in this range.",
        "insufficient": "Insufficient coverage",
        "down_deg": "Down / degraded", "int_longest": "Interruptions · longest",
        "heat_help": "Point at a cell, or click the grid and use the arrow keys, to read its figures.",
    },
    "bs": {
        "analytics": "Analitika", "reliability": "Pouzdanost",
        "analytics_hint": "Statistika ponderisana intervalima za svaku snimljenu provjeru u odabranom periodu. "
                          "Internet brojke ne uključuju vrijeme na drugoj mreži; lokalne provjere su prikazane odvojeno.",
        "reliability_hint": "Kada je restoran bio pogođen: radni periodi, obrasci po danu i satu, dnevna pouzdanost, "
                            "poređenje s uobičajenim, DNS, Wi-Fi i Ethernet.",
        "all_paths": "Sve putanje", "all_checks": "Sve provjere", "internet": "Internet",
        "local": "Lokalne provjere", "recalc": "Izračunaj ponovo", "computing": "Računanje statistike…",
        "computed": "Izračunato za {s} iz {n} minutnih sažetaka",
        "waiting": "Čeka se odabrani period.",
        "empty": "U ovom periodu još nema snimljenih provjera. Statistika se pojavljuje kada se sažme prva minuta.",
        "error": "Statistika nije izračunata: {e}",
        "series": "Provjere i krajnje tačke", "series_hint": "Dostupnost = vrijeme rada ÷ posmatrano vrijeme. Pokrivenost = posmatrano ÷ period. "
                  "Percentili su od jednominutnih prosjeka kašnjenja za cijeli period.",
        "raw": "Tačno kašnjenje, nedavni uzorak", "raw_hint": "Tačni percentili i jitter (prosječna promjena između uzastopnih odgovora) "
               "iz sirovih uzoraka, {span}.",
        "durations": "Trajanje prekida", "durations_hint": "Prekid je niz susjednih minuta s neuspjelim verifikovanim provjerama.",
        "correlation": "Obje putanje istovremeno", "conditional": "Kontekst iste putanje",
        "basis": "Osnova podataka", "charts": "Vremenska linija",
        "path": "Putanja", "check": "Provjera", "target": "Cilj", "availability": "Dostupnost",
        "coverage": "Pokrivenost", "downtime": "Zastoj", "degraded": "Usporeno", "interruptions": "Prekidi",
        "longest": "Najduži", "mtbi": "MTBI / MTTR", "loss": "Gubitak", "samples": "Uzorci", "jitter": "Jitter",
        "unknown": "Nepoznato", "either": "Bilo koja putanja",
        "trading": "Radno vrijeme {h}", "trading_split": "Radno vrijeme u odnosu na ostatak dana",
        "periods": "Periodi gužve", "period": "Period", "hours": "Sati",
        "heat": "Dan i sat", "heat_hint": "Sarajevsko vrijeme. Šrafirana polja su posmatrana manje od 80% vremena; prazna nisu posmatrana.",
        "daily": "Dnevna pouzdanost", "daily_hint": "Dostupnost interneta po sarajevskom danu (stupci od najslabijeg dana do 100%).",
        "baselines": "Poređenje s uobičajenim", "baselines_hint": "Trenutna medijana prema istim satima do 7 ranijih dana "
                     "(7-dnevni prozor: sedmica ranije). Robusni z = (trenutno − uobičajeno) ÷ (1,4826 × MAD); |z| ≥ 3 se označava. "
                     "EWMA: poluživot 15 minuta. Ne pravi se prognoza.",
        "series_col": "Serija", "window": "Prozor", "current": "Trenutno", "usual": "Uobičajeno", "spread": "MAD",
        "z": "Robusni z", "indicator": "Pokazatelj", "ewma": "EWMA",
        "dns": "DNS resolveri", "wifi": "Wi-Fi", "ethernet": "Ethernet", "resolver": "Resolver",
        "success": "Uspjeh", "failures": "Greške", "ap": "Pristupna tačka", "quality": "Kvalitet",
        "aps_hint": "Pristupne tačke viđene u nedavnom sirovom uzorku ({span}).",
        "roams": "Prelazi", "link_changes": "Promjene veze", "errors": "Greške interfejsa",
        "gw_loss": "Gubitak do gatewaya", "issue_rate": "Minute s problemom",
        "not_shown": "Nije prikazano", "observed": "posmatrano",
        "no_ap": "U ovom periodu nije zabilježen identitet pristupne tačke.",
        "insufficient": "Nedovoljna pokrivenost",
        "down_deg": "Zastoj / usporeno", "int_longest": "Prekidi · najduži",
        "heat_help": "Pokažite na polje, ili kliknite mrežu i koristite strelice, da vidite njegove brojke.",
    },
}
PERIOD_BS = {"Overnight": "Noć", "Before opening": "Prije otvaranja", "Lunch": "Ručak",
             "Afternoon": "Popodne", "Evening": "Večer", "After closing": "Nakon zatvaranja"}
HEAT_BS = {"Internet service": "Internet usluga", "Ethernet internet": "Ethernet internet",
           "Wi-Fi internet": "Wi-Fi internet", "DNS failures": "DNS greške",
           "Gateway loss": "Gubitak do gatewaya", "Wi-Fi issues": "Wi-Fi problemi",
           "Ethernet issues": "Ethernet problemi"}
SERIES_BS = {"Internet latency": "latencija interneta", "Internet availability": "dostupnost interneta",
             "Gateway latency": "latencija gatewaya", "Gateway loss": "gubitak do gatewaya",
             "DNS latency": "DNS latencija"}
WINDOW_BS = {"7 days": "7 dana"}


def series_name(name, lang):
    if lang != "bs":
        return name
    path, _, rest = name.partition(" ")
    return f"{path} · {SERIES_BS.get(rest, rest)}"


INDICATOR_BS = {"Insufficient data": "Nedovoljno podataka", "Within usual range": "U uobičajenom rasponu",
                "Worse than usual": "Lošije od uobičajenog", "Better than usual": "Bolje od uobičajenog"}
DAYS = {"en": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
        "bs": ("Pon", "Uto", "Sri", "Čet", "Pet", "Sub", "Ned")}
CHECKS = (("all", None), ("internet", ("internet", "service", "tcp", "dns", "https", "system_dns")),
          ("tcp", ("tcp",)), ("dns", ("dns", "system_dns")), ("https", ("https",)),
          ("gateway", ("gateway",)), ("device", ("device",)), ("local", ("gateway", "device", "link",
                                                                       "wifi", "counters")))
CHECK_LABEL = {"en": {"all": "All checks", "internet": "Internet checks", "tcp": "TCP", "dns": "DNS",
                      "https": "HTTPS", "gateway": "Gateway", "device": "Devices", "local": "Local checks"},
               "bs": {"all": "Sve provjere", "internet": "Internet provjere", "tcp": "TCP", "dns": "DNS",
                      "https": "HTTPS", "gateway": "Gateway", "device": "Uređaji", "local": "Lokalne provjere"}}


def say(lang, en, bs):
    return bs if lang == "bs" else en


def note_text(note, lang):
    code = note.get("code") if isinstance(note, dict) else None
    if code == "low_coverage":
        return say(lang, f"{note['path']} internet coverage is {fpct(note['coverage'], 1)}; its figures rest on "
                         "partial observation.",
                   f"Pokrivenost interneta za {note['path']} je {fpct(note['coverage'], 1)}; brojke se zasnivaju "
                   "na djelimičnom posmatranju.")
    if code == "no_internet":
        return say(lang, "No verified internet checks were recorded in this range.",
                   "U ovom periodu nisu zabilježene verifikovane internet provjere.")
    if code == "outside":
        return say(lang, f"{note['count']:,} minute summaries from a different network were excluded from "
                         "internet figures; local checks remain.",
                   f"{note['count']:,} minutnih sažetaka s druge mreže isključeno je iz internet brojki; "
                   "lokalne provjere ostaju.")
    if code == "raw_truncated":
        return say(lang, "The recent raw subset reached its size limit; exact percentiles use fewer samples "
                         "than the window.",
                   "Nedavni sirovi uzorak dostigao je granicu veličine; tačni percentili koriste manje uzoraka "
                   "od prozora.")
    return str(note)


def lang_of(view):
    lang = view.get("language") or (view.get("settings") or {}).get("language") or "en"
    return lang if lang in T else "en"


def tr(lang, key, **kw):
    text = T.get(lang, T["en"]).get(key) or T["en"].get(key, key)
    return text.format(**kw) if kw else text


# ----------------------------------------------------------------- formatting
def fpct(v, digits=2):
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return DASH
    if v == 100:
        return "100%"
    if v >= 99.995 and v < 100:
        return "99.99%" if digits >= 2 else f"{v:.{digits}f}%"
    return f"{v:.{digits}f}%"


def fms(v):
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return DASH
    return f"{v:.1f} ms" if v < 100 else f"{v:.0f} ms"


def fdur(ms):
    if not isinstance(ms, (int, float)) or isinstance(ms, bool):
        return DASH
    if ms <= 0:
        return "0 s"
    s = ms / 1000
    if s < 60:
        return f"{s:.0f} s" if s >= 10 else f"{s:.1f} s"
    m = s / 60
    if m < 60:
        return f"{int(m)} min {int(s % 60):02d} s"
    h = m / 60
    if h < 48:
        return f"{int(h)} h {int(m % 60):02d} min"
    return f"{h / 24:.1f} d"


def fnum(v, digits=2):
    return DASH if not isinstance(v, (int, float)) or isinstance(v, bool) else f"{v:.{digits}f}"


def tone_for_availability(v):
    if not isinstance(v, (int, float)):
        return C.INK3
    return C.OK if v >= 99.9 else C.WARN if v >= 99.0 else C.BAD


# ----------------------------------------------------------------- shared computation
def range_key(view):
    """(start, end) to analyse; live windows are bucketed to limit recomputation."""
    start, end = view.get("start_ms"), view.get("end_ms")
    if not isinstance(start, int) or not isinstance(end, int) or end <= start:
        return None
    span = end - start
    # A live window's start and end may come from clock reads a few ms apart (a busy
    # host widens that): use the requested length when given, else whole seconds, so
    # jitter never changes the key and never triggers a recalculation.
    seconds = view.get("seconds")
    if isinstance(seconds, int) and not isinstance(seconds, bool) and seconds > 0 \
            and abs(span - seconds * 1000) <= 5000:
        span = seconds * 1000
    elif span >= 2000:
        span = int(round(span / 1000.0)) * 1000
    step = MINUTE if span <= 6 * HOUR else 5 * MINUTE if span <= 7 * DAY else 15 * MINUTE
    end_b = end // step * step
    if end_b <= start:                   # range shorter than one bucket: keep it exact
        end_b = end
    cfg = view.get("settings") or {}
    return (end_b - span, end_b, int(cfg.get("trading_start", 12)), int(cfg.get("trading_end", 21)))


class Store:
    """One analysis shared by both pages."""

    STALE_S = 180.0      # a request with no answer after this may be replaced

    def __init__(self):
        self.key = None
        self.result = None
        self.pending = None
        self.pending_since = 0.0
        self.listeners: list = []
        self.error = None

    def listen(self, method):
        self.listeners.append(weakref.WeakMethod(method))

    def want(self, action, key, force=False):
        if key is None or (not force and (key == self.key or key == self.pending)):
            return False
        busy = self.pending is not None and time.monotonic() - self.pending_since < self.STALE_S
        if busy and not force:
            return False
        self.pending = key
        self.pending_since = time.monotonic()
        start, end, ts, te = key

        def work(db):
            try:
                return {"ok": analyze(db, start, end, {"trading_start": ts, "trading_end": te})}
            except Exception as exc:  # surfaced in the page, never raised into the worker
                return {"error": f"{type(exc).__name__}: {exc}"[:200]}

        def then(result):
            if self.pending == key:
                self.pending = None
            self.key = key
            if isinstance(result, dict) and "ok" in result:
                self.result, self.error = result["ok"], None
            else:
                self.error = (result or {}).get("error", "unknown error") if isinstance(result, dict) \
                    else "unknown error"
            alive = []
            for ref in self.listeners:
                fn = ref()
                if fn is not None:
                    alive.append(ref)
                    fn()
            self.listeners = alive

        action("work", {"fn": work, "then": then, "label": "Calculating reliability statistics"})
        return True


STORE = Store()


# ----------------------------------------------------------------- small widgets
class Tile(QFrame):
    def __init__(self, caption=""):
        super().__init__()
        self.setProperty("inset", True)
        self.setMinimumWidth(150)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 9, 12, 10)
        lay.setSpacing(2)
        self.caption = label(caption, "muted")
        self.value = QLabel(DASH)
        self.value.setFont(font(22, QFont.Weight.DemiBold))
        self.sub = label("", "faint")
        self.sub.setWordWrap(True)
        for w in (self.caption, self.value, self.sub):
            lay.addWidget(w)

    def set(self, caption, value, sub="", color=None):
        self.caption.setText(caption)
        self.value.setText(value)
        self.value.setStyleSheet(f"color:{color or C.INK};")
        self.sub.setText(sub)
        self.setAccessibleName(f"{caption}: {value}. {sub}")


class HeatMap(QWidget):
    """7 x 24 grid (Sarajevo weekday x hour); keyboard and pointer accessible."""

    cellFocused = Signal(object)

    LEFT, TOP, CELL_H, GAP = 46, 22, 22, 2

    def __init__(self):
        super().__init__()
        self.grid = None
        self.mode = "availability"
        self.lang = "en"
        self.trading = (12, 21)
        self.focus = None
        self.hover = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumHeight(self.TOP + 7 * self.CELL_H + 8)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Weekday and hour heatmap")

    def sizeHint(self):
        return QSize(900, self.TOP + 7 * self.CELL_H + 8)

    def set_data(self, grid, mode, lang, trading):
        self.grid, self.mode, self.lang, self.trading = grid, mode, lang, trading
        self.update()
        self.cellFocused.emit(self.focus)

    def _geom(self):
        w = (self.width() - self.LEFT - 4) / 24.0
        return w, self.CELL_H

    def cell_at(self, pos):
        w, h = self._geom()
        x, y = pos.x() - self.LEFT, pos.y() - self.TOP
        if x < 0 or y < 0:
            return None
        c, r = int(x // w), int(y // h)
        return (r, c) if 0 <= r < 7 and 0 <= c < 24 else None

    def badness(self, cell):
        v = cell.get("value")
        if v is None:
            return None
        if self.mode == "availability":
            return min(1.0, max(0.0, (100.0 - v) / 1.0))      # 1% downtime = full scale
        return min(1.0, max(0.0, v / 5.0))                    # 5% failures = full scale

    def color(self, b):
        if b is None:
            return QColor(C.BG2)
        if b <= 0:
            return mix(C.BG3, C.OK, 0.28)
        if b < 0.5:
            return mix(mix(C.BG3, C.OK, 0.28), C.WARN, min(1.0, 0.35 + b * 1.3))
        return mix(C.WARN, C.BAD, min(1.0, (b - 0.5) * 2))

    def describe(self, rc):
        if rc is None or not self.grid:
            return ""
        r, c = rc
        cell = self.grid[r][c]
        day = DAYS[self.lang][r]
        when = f"{day} {c:02d}:00–{(c + 1):02d}:00"
        v = cell.get("value")
        what = tr(self.lang, "availability") if self.mode == "availability" else tr(self.lang, "failures")
        if v is None:
            return f"{when} · {tr(self.lang, 'unknown')}"
        cov = cell.get("coverage")
        extra = f" · {tr(self.lang, 'coverage')} {fpct(cov, 1)}" if cov is not None else ""
        if self.mode == "availability":
            extra += f" · {tr(self.lang, 'downtime')} {fdur(cell.get('down_ms'))}"
        elif cell.get("n"):
            extra += f" · n={cell['n']}"
        return f"{when} · {what} {fpct(v)}{extra}"

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self._geom()
        p.setFont(font(11))
        ink3 = QColor(C.INK3)
        # trading band
        ts, te = self.trading
        band = QRectF(self.LEFT + ts * w, 3, (te - ts) * w - self.GAP, 3)
        p.fillRect(band, alpha(C.NET, 0.55))
        for hr in range(0, 24, 2):
            p.setPen(ink3)
            p.drawText(QRectF(self.LEFT + hr * w, 6, w * 2, self.TOP - 6),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"{hr:02d}")
        for r in range(7):
            p.setPen(ink3)
            p.drawText(QRectF(0, self.TOP + r * h, self.LEFT - 8, h),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, DAYS[self.lang][r])
            for c in range(24):
                rect = QRectF(self.LEFT + c * w, self.TOP + r * h, w - self.GAP, h - self.GAP)
                cell = self.grid[r][c] if self.grid else {}
                b = self.badness(cell) if self.grid else None
                p.setPen(Qt.PenStyle.NoPen)
                if self.grid and cell.get("span_ms", 0) == 0:
                    p.setBrush(QColor(C.BG1))
                else:
                    p.setBrush(self.color(b))
                p.drawRoundedRect(rect, 3, 3)
                cov = cell.get("coverage") if self.grid else None
                if b is not None and isinstance(cov, (int, float)) and cov < 80:
                    p.setBrush(QBrush(alpha(C.INK, 0.22), Qt.BrushStyle.BDiagPattern))
                    p.drawRoundedRect(rect, 3, 3)
                if (r, c) in (self.hover, self.focus):
                    p.setPen(QPen(QColor(C.INK) if (r, c) == self.focus and self.hasFocus()
                                  else alpha(C.INK, 0.6), 1.4))
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawRoundedRect(rect.adjusted(0.7, 0.7, -0.7, -0.7), 3, 3)
        p.end()

    def mouseMoveEvent(self, e):
        rc = self.cell_at(e.position())
        if rc != self.hover:
            self.hover = rc
            self.update()
        if rc is not None:
            QToolTip.showText(e.globalPosition().toPoint(), self.describe(rc), self)
        else:
            QToolTip.hideText()

    def leaveEvent(self, _e):
        self.hover = None
        self.update()

    def mousePressEvent(self, e):
        rc = self.cell_at(e.position())
        if rc is not None:
            self.focus = rc
            self.setFocus()
            self.cellFocused.emit(rc)
            self.update()

    def keyPressEvent(self, e):
        r, c = self.focus or (0, 0)
        moves = {Qt.Key.Key_Left: (0, -1), Qt.Key.Key_Right: (0, 1), Qt.Key.Key_Up: (-1, 0),
                 Qt.Key.Key_Down: (1, 0)}
        if e.key() in moves:
            dr, dc = moves[e.key()]
            self.focus = ((r + dr) % 7, (c + dc) % 24)
            self.cellFocused.emit(self.focus)
            self.setAccessibleDescription(self.describe(self.focus))
            self.update()
        else:
            super().keyPressEvent(e)

    def focusInEvent(self, e):
        if self.focus is None:
            self.focus = (0, 0)
            self.cellFocused.emit(self.focus)
        self.update()
        super().focusInEvent(e)

    def focusOutEvent(self, e):
        self.update()
        super().focusOutEvent(e)


class DailyBars(QWidget):
    """Availability per local day; hatched when coverage < 80 %."""

    def __init__(self):
        super().__init__()
        self.days = []
        self.lang = "en"
        self.hover = None
        self.setMouseTracking(True)
        self.setMinimumHeight(118)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_data(self, days, lang):
        self.days, self.lang = days, lang
        self.update()

    def _floor(self):
        values = [d["value"] for d in self.days if d["value"] is not None]
        lo = min(values) if values else 99.0
        return max(0.0, min(99.0, math.floor(lo * 10) / 10 - 0.1))

    def _bar(self, i):
        n = max(1, len(self.days))
        w = (self.width() - 40) / n
        return QRectF(36 + i * w, 8, max(2.0, w - 2), self.height() - 30)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(font(11))
        floor = self._floor()
        top, bottom = 8, self.height() - 22
        for frac, text in ((0.0, "100%"), (1.0, f"{floor:.1f}%")):
            y = top + frac * (bottom - top)
            p.setPen(QPen(QColor(C.LINE), 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(34, y), QPointF(self.width() - 2, y))
            p.setPen(QColor(C.INK3))
            p.drawText(QRectF(0, y - 8, 32, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, text)
        if not self.days:
            p.setPen(QColor(C.INK3))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, DASH)
            return
        n = len(self.days)
        stride = max(1, math.ceil(n / 12))
        for i, d in enumerate(self.days):
            r = self._bar(i)
            v = d["value"]
            if v is None:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(C.BG2))
                p.drawRoundedRect(QRectF(r.x(), bottom - 4, r.width(), 4), 1.5, 1.5)
            else:
                frac = (100.0 - v) / max(1e-9, 100.0 - floor)
                y = top + min(1.0, frac) * (bottom - top)
                bar = QRectF(r.x(), y, r.width(), max(2.0, bottom - y))
                color = QColor(tone_for_availability(v))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(alpha(color, 0.9 if i == self.hover else 0.7))
                p.drawRoundedRect(bar, 2, 2)
                if isinstance(d.get("coverage"), (int, float)) and d["coverage"] < 80:
                    p.setBrush(QBrush(alpha(C.INK, 0.35), Qt.BrushStyle.BDiagPattern))
                    p.drawRoundedRect(bar, 2, 2)
            if i % stride == 0:
                p.setPen(QColor(C.INK3))
                p.drawText(QRectF(r.x() - 20, bottom + 4, r.width() + 40, 16),
                           Qt.AlignmentFlag.AlignCenter, d["label"])
        p.end()

    def mouseMoveEvent(self, e):
        x = e.position().x()
        n = len(self.days)
        hit = None
        for i in range(n):
            r = self._bar(i)
            if r.left() <= x <= r.right() + 2:
                hit = i
                break
        if hit != self.hover:
            self.hover = hit
            self.update()
        if hit is not None:
            d = self.days[hit]
            QToolTip.showText(e.globalPosition().toPoint(),
                              f"{d['day']} · {tr(self.lang, 'availability')} {fpct(d['value'], 3)} · "
                              f"{tr(self.lang, 'coverage')} {fpct(d.get('coverage'), 1)} · "
                              f"{tr(self.lang, 'downtime')} {fdur(d.get('down_ms'))}", self)

    def leaveEvent(self, _e):
        self.hover = None
        self.update()


class Histogram(QWidget):
    """Horizontal bars: interruption counts per duration bin, one colour per path."""

    def __init__(self):
        super().__init__()
        self.rows = []      # [(label, {path: count})]
        self.setMinimumHeight(6 * 22 + 8)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_data(self, rows):
        self.rows = rows
        self.setMinimumHeight(max(1, len(rows)) * 22 + 8)
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(font(12))
        biggest = max([c for _, d in self.rows for c in d.values()] + [1])
        colors = {"Ethernet": C.ETH, "Wi-Fi": C.WIFI, "System": C.NET}
        width = self.width() - 150
        for i, (name, counts) in enumerate(self.rows):
            y = 4 + i * 22
            p.setPen(QColor(C.INK2))
            p.drawText(QRectF(0, y, 80, 18), Qt.AlignmentFlag.AlignVCenter, name)
            x = 86.0
            k = max(1, len(counts))
            for path, n in counts.items():
                h = 16 / k
                length = (width * n / biggest) if n else 0
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(colors.get(path, C.INK3)))
                if length:
                    p.drawRoundedRect(QRectF(x, y + 1 + list(counts).index(path) * h, length, h - 1), 2, 2)
            total = " / ".join(str(n) for n in counts.values())
            p.setPen(QColor(C.INK))
            p.drawText(QRectF(self.width() - 60, y, 60, 18),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, total)
        p.end()


def sort_keys(table: Table, numeric_rows):
    """Attach numeric sort keys to formatted cells (Table sorts on UserRole+1)."""
    for i in range(table.rowCount()):
        cell = table.item(i, 0)
        idx = cell.data(Qt.ItemDataRole.UserRole) if cell else None
        if not isinstance(idx, int) or idx >= len(numeric_rows):
            continue
        for j, v in enumerate(numeric_rows[idx]):
            item = table.item(i, j)
            if item is not None and isinstance(v, (int, float)) and not isinstance(v, bool):
                item.setData(Qt.ItemDataRole.UserRole + 1, v)


SHORT_KIND = {"internet": "Internet", "service": "Either path", "tcp": "TCP", "dns": "DNS",
              "https": "HTTPS", "gateway": "Gateway", "device": "Device", "link": "Link",
              "wifi": "Wi-Fi assoc.", "counters": "Counters", "system_dns": "System DNS"}
SHORT_KIND_BS = {"service": "Bilo koja putanja", "gateway": "Gateway", "device": "Uređaj",
                 "link": "Veza", "wifi": "Wi-Fi asoc.", "counters": "Brojači", "system_dns": "Sistemski DNS"}


def kind_name(kind, lang):
    return (SHORT_KIND_BS.get(kind) if lang == "bs" else None) or SHORT_KIND.get(kind, kind)


def insertion_order(table: Table):
    """Sortable on click, but rows stay in analysis order until a header is clicked."""
    table.setSortingEnabled(True)
    table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)


def fit_columns(table: Table, cap=150):
    """Tight widths so wide tables fit a 1366 px window; the stretch column takes the rest."""
    fm = table.fontMetrics()
    head = table.horizontalHeader()
    stretch = getattr(table, "_stretch", -1)
    for j in range(table.columnCount()):
        if j == stretch:
            continue
        title = table.horizontalHeaderItem(j).text() if table.horizontalHeaderItem(j) else ""
        width = fm.horizontalAdvance(title) + 26
        for i in range(min(table.rowCount(), 60)):
            item = table.item(i, j)
            if item is not None:
                width = max(width, fm.horizontalAdvance(item.text()) + 20)
        table.setColumnWidth(j, max(56, min(cap, width)))
    head.setMinimumSectionSize(48)


def segmented(names, on_pick):
    box = QHBoxLayout()
    box.setSpacing(0)
    group = QButtonGroup(box)
    group.setExclusive(True)
    buttons = []
    for i, name in enumerate(names):
        b = QPushButton(name)
        b.setCheckable(True)
        b.setProperty("kind", "seg")
        b.setMinimumHeight(30)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        group.addButton(b, i)
        box.addWidget(b)
        buttons.append(b)
    group.idClicked.connect(on_pick)
    box.addStretch()
    if buttons:
        buttons[0].setChecked(True)
    return box, group, buttons


# ----------------------------------------------------------------- base page
class _StatsPage(Page):
    title_key = "analytics"
    hint_key = "analytics_hint"

    def __init__(self, action, store: Store | None = None):
        self.lang = "en"
        super().__init__(action, tr("en", self.title_key), tr("en", self.hint_key))
        self.description = self.body.itemAt(1).widget()
        self.store = store or STORE
        self.store.listen(self._on_result)
        self._shown_key = None
        self.status = label(tr("en", "waiting"), "muted")
        self.recalc = button(tr("en", "recalc"), self._recalculate, "ghost")
        self.head.addWidget(self.status)
        self.head.addWidget(self.recalc)
        self.empty_card, empty = panel()
        self.empty_text = label(tr("en", "waiting"), "muted", True)
        empty.addWidget(self.empty_text)
        self.body.addWidget(self.empty_card)
        self.content_box = QWidget()
        self.stack = QVBoxLayout(self.content_box)
        self.stack.setContentsMargins(0, 0, 0, 0)
        self.stack.setSpacing(14)
        self.body.addWidget(self.content_box)
        self.content_box.hide()

    # cards -----------------------------------------------------------
    def card(self, title, hint=""):
        frame, lay = panel(title, hint)
        self.stack.addWidget(frame)
        return frame, lay

    def retitle(self, frame, title, hint=""):
        lay = frame.layout()
        if lay.count() and isinstance(lay.itemAt(0).widget(), QLabel):
            lay.itemAt(0).widget().setText(title)
        if hint and lay.count() > 1 and isinstance(lay.itemAt(1).widget(), QLabel):
            lay.itemAt(1).widget().setText(hint)

    # data flow -------------------------------------------------------
    def refresh(self, view):
        super().refresh(view)
        lang = lang_of(view)
        if lang != self.lang:
            self.lang = lang
            self.relabel()
        key = range_key(view)
        if key is None:
            self._set_status(tr(self.lang, "waiting"))
            return
        if self.store.want(self.action, key) and self.store.pending == key:
            self._set_status(tr(self.lang, "computing"))
        if self.store.key is not None and self._shown_key != self.store.key:
            self._on_result()

    def _recalculate(self):
        key = range_key(self.view)
        if key is not None and self.store.want(self.action, key, force=True) \
                and self.store.pending == key:
            self._set_status(tr(self.lang, "computing"))

    def _set_status(self, text):
        self.status.setText(text)

    def _on_result(self):
        if not isValid(self):     # page deleted while a calculation was running
            return
        self._shown_key = self.store.key
        if self.store.error:
            self._set_status("")
            self.empty_text.setText(tr(self.lang, "error", e=self.store.error))
            self.empty_card.show()
            self.content_box.hide()
            return
        r = self.store.result
        if not r or not r.get("series"):
            self.empty_text.setText(tr(self.lang, "empty"))
            self.empty_card.show()
            self.content_box.hide()
            self._set_status("")
            return
        self.empty_card.hide()
        self.content_box.show()
        secs = (r.get("compute_ms") or 0) / 1000
        self._set_status(tr(self.lang, "computed", s=f"{secs:.1f} s", n=f"{r.get('rollup_rows', 0):,}"))
        self.show_result(r)

    def relabel(self):
        self.head.itemAt(0).widget().setText(tr(self.lang, self.title_key))
        self.description.setText(tr(self.lang, self.hint_key))
        self.recalc.setText(tr(self.lang, "recalc"))

    def show_result(self, r):  # pragma: no cover - overridden
        pass


# ----------------------------------------------------------------- Analytics
class AnalyticsPage(_StatsPage):
    title_key = "analytics"
    hint_key = "analytics_hint"

    def __init__(self, action, store: Store | None = None):
        super().__init__(action, store)
        from app.ui.charts import ChartPanel
        # Timeline first: it reflects the live view directly, independent of analysis.
        self.chart_card, chart_lay = panel(tr("en", "charts"))
        self.charts = ChartPanel(action)
        self.charts.setMinimumHeight(420)
        chart_lay.addWidget(self.charts)
        self.body.insertWidget(self.body.indexOf(self.empty_card), self.chart_card)

        filters = QHBoxLayout()
        filters.setSpacing(8)
        self.path = QComboBox()
        self.check = QComboBox()
        for box in (self.path, self.check):
            box.setMinimumHeight(31)
            box.setMinimumWidth(150)
            box.currentIndexChanged.connect(lambda _i: self._redraw())
            filters.addWidget(box)
        filters.addStretch()
        self.stack.addLayout(filters)
        self._fill_filters()

        tiles = QHBoxLayout()
        tiles.setSpacing(10)
        self.tiles = {}
        for p in (*PATHS, "System"):
            t = Tile()
            self.tiles[p] = t
            tiles.addWidget(t)
        self.stack.addLayout(tiles)

        self.series_card, lay = self.card(tr("en", "series"), tr("en", "series_hint"))
        self.table = Table(self._series_headers(), height=300, stretch=9)
        insertion_order(self.table)
        lay.addWidget(self.table)

        row = QHBoxLayout()
        row.setSpacing(14)
        self.hist_card, hl = panel(tr("en", "durations"), tr("en", "durations_hint"))
        self.hist = Histogram()
        hl.addWidget(self.hist)
        self.hist_legend = QLabel("")
        self.hist_legend.setTextFormat(Qt.TextFormat.RichText)
        self.hist_legend.setFont(font(12))
        hl.addWidget(self.hist_legend)
        self.corr_card, cl = panel(tr("en", "correlation"))
        self.corr_text = label("", "muted", True)
        cl.addWidget(self.corr_text)
        self.cond_title = label(tr("en", "conditional"), "h3")
        cl.addWidget(self.cond_title)
        self.cond_text = label("", "muted", True)
        cl.addWidget(self.cond_text)
        cl.addStretch()
        row.addWidget(self.hist_card, 1)
        row.addWidget(self.corr_card, 1)
        self.stack.addLayout(row)

        self.raw_card, rl = self.card(tr("en", "raw"), tr("en", "raw_hint", span=DASH))
        self.raw_table = Table(self._raw_headers(), height=220, stretch=2)
        insertion_order(self.raw_table)
        rl.addWidget(self.raw_table)

        self.basis_card, bl = self.card(tr("en", "basis"))
        self.basis = label("", "muted", True)
        bl.addWidget(self.basis)

    def _series_headers(self):
        L = self.lang
        return [tr(L, "path"), tr(L, "check"), tr(L, "target"), tr(L, "availability"), tr(L, "coverage"),
                tr(L, "down_deg"), tr(L, "int_longest"), tr(L, "mtbi"), "p50 / p95 / p99", tr(L, "loss")]

    def _raw_headers(self):
        L = self.lang
        return [tr(L, "path"), tr(L, "check"), tr(L, "target"), tr(L, "samples"), "p50", "p90", "p95", "p99",
                tr(L, "jitter")]

    def _fill_filters(self):
        pi, ci = max(0, self.path.currentIndex()), max(0, self.check.currentIndex())
        for box in (self.path, self.check):
            box.blockSignals(True)
            box.clear()
        self.path.addItems([tr(self.lang, "all_paths"), *PATHS, tr(self.lang, "either")])
        self.check.addItems([CHECK_LABEL[self.lang][k] for k, _ in CHECKS])
        self.path.setCurrentIndex(pi)
        self.check.setCurrentIndex(ci)
        for box in (self.path, self.check):
            box.blockSignals(False)

    def relabel(self):
        super().relabel()
        self._fill_filters()
        self.table.setHorizontalHeaderLabels(self._series_headers())
        self.raw_table.setHorizontalHeaderLabels(self._raw_headers())
        L = self.lang
        self.retitle(self.chart_card, tr(L, "charts"))
        self.retitle(self.series_card, tr(L, "series"), tr(L, "series_hint"))
        self.retitle(self.hist_card, tr(L, "durations"), tr(L, "durations_hint"))
        self.retitle(self.corr_card, tr(L, "correlation"))
        self.cond_title.setText(tr(L, "conditional"))
        self.retitle(self.raw_card, tr(L, "raw"))
        self.retitle(self.basis_card, tr(L, "basis"))

    def refresh(self, view):
        self.charts.refresh(view)
        super().refresh(view)

    def _redraw(self):
        if self.store.result and self._shown_key == self.store.key:
            self.show_result(self.store.result)

    def _selected(self, s):
        pi = self.path.currentIndex()
        if pi == 1 and s["path"] != "Ethernet" or pi == 2 and s["path"] != "Wi-Fi" or \
                pi == 3 and s["path"] != "System":
            return False
        kinds = CHECKS[max(0, self.check.currentIndex())][1]
        return kinds is None or s["kind"] in kinds

    def show_result(self, r):
        L = self.lang
        span = r["length_ms"]
        for p, tile in self.tiles.items():
            info = (r["paths"].get(p) or {}).get("internet")
            name = tr(L, "either") if p == "System" else p
            if not info:
                tile.set(name, DASH, tr(L, "not_shown") if p == "System" else tr(L, "unknown"))
                tile.setVisible(p != "System")
                continue
            tile.setVisible(True)
            sub = (f"{tr(L, 'coverage')} {fpct(info['coverage'], 1)} · {tr(L, 'downtime')} {fdur(info['down_ms'])}\n"
                   f"{info['interruptions']} {tr(L, 'interruptions').lower()} · {tr(L, 'longest').lower()} "
                   f"{fdur(info['longest_ms'])}")
            color = tone_for_availability(info["availability"])
            if (info["coverage"] or 0) < 80:
                sub = tr(L, "insufficient") + " · " + sub
                color = C.INK2
            tile.set(name, fpct(info["availability"], 3), sub, color)

        rows, nums, payloads = [], [], []
        for s in r["series"]:
            if not self._selected(s):
                continue
            inter = f"{s['interruptions']}" + (f" ({s['micro']} < 1 min)" if s["micro"] else "") + (
                f" · {fdur(s['longest_ms'])}" if s["interruptions"] else "")
            down = fdur(s["down_ms"]) + (f" / {fdur(s['degraded_ms'])}" if s["degraded_threshold_ms"] else "")
            mt = (f"{fdur(s['mtbi_ms'])} / {fdur(s['mttr_ms'])}" if s["interruptions"] else DASH)
            pct3 = (f"{fnum(s['p50'], 1)} / {fnum(s['p95'], 1)} / {fnum(s['p99'], 1)} ms"
                    if s["p50"] is not None else DASH)
            rows.append((s["path"], kind_name(s["kind"], L), s["target"], fpct(s["availability"], 3),
                         fpct(s["coverage"], 1), down, inter, mt, pct3,
                         fpct(s["loss"]) if s["loss"] is not None else DASH))
            nums.append((None, None, None, s["availability"], s["coverage"], s["down_ms"],
                         s["interruptions"], s["mtbi_ms"], s["p95"], s["loss"]))
            payloads.append({"id": f"{s['path']}|{s['kind']}|{s['target']}", **s})
        self.table.fill(rows, payloads, empty=tr(L, "empty"))
        sort_keys(self.table, nums)
        fit_columns(self.table, 200)

        hist_rows = []
        inet = {p: (r["paths"].get(p) or {}).get("internet") for p in (*PATHS, "System")}
        inet = {p: v for p, v in inet.items() if v}
        if inet:
            labels = [b["label"] for b in next(iter(inet.values()))["histogram"]]
            for i, name in enumerate(labels):
                hist_rows.append((name, {p: v["histogram"][i]["count"] for p, v in inet.items()}))
        self.hist.set_data(hist_rows)
        colors = {"Ethernet": C.ETH, "Wi-Fi": C.WIFI, "System": C.NET}
        self.hist_legend.setText("&nbsp;&nbsp;&nbsp;".join(
            f"<span style='color:{colors[p]}'>■</span> <span style='color:{C.INK2}'>"
            f"{tr(L, 'either') if p == 'System' else p}</span>" for p in inet) or DASH)

        c = r["correlation"]
        ev = c["evidence"]
        if c.get("status") == "shown":
            lift = f" (×{c['lift']:.1f})" if c.get("lift") else ""
            self.corr_text.setText(say(
                L,
                f"{c['minutes_both']:,} minutes observed on both paths; distinct verified sources confirmed in "
                f"{ev['distinct_minutes']} of {ev['checked_minutes']} sampled minutes.\n"
                f"Ethernet down {c['eth_down_min']} min, Wi-Fi down {c['wifi_down_min']} min, both down "
                f"{c['both_down_min']} min.\n"
                f"P(Wi-Fi down | Ethernet down) = {fpct(c['p_wifi_given_eth'], 1)} · "
                f"P(Ethernet down | Wi-Fi down) = {fpct(c['p_eth_given_wifi'], 1)}.\n"
                f"Expected overlap if independent: {c['expected_both_if_independent']:.2f} min{lift}. "
                "Shared outages point upstream of both adapters (router, ISP or a common service); "
                "this is an association, not proof of cause.",
                f"{c['minutes_both']:,} minuta posmatrano na obje putanje; različiti verifikovani izvori potvrđeni u "
                f"{ev['distinct_minutes']} od {ev['checked_minutes']} uzorkovanih minuta.\n"
                f"Ethernet bez veze {c['eth_down_min']} min, Wi-Fi {c['wifi_down_min']} min, obje istovremeno "
                f"{c['both_down_min']} min.\n"
                f"P(Wi-Fi ne radi | Ethernet ne radi) = {fpct(c['p_wifi_given_eth'], 1)} · "
                f"P(Ethernet ne radi | Wi-Fi ne radi) = {fpct(c['p_eth_given_wifi'], 1)}.\n"
                f"Očekivano preklapanje da su nezavisne: {c['expected_both_if_independent']:.2f} min{lift}. "
                "Zajednički prekidi upućuju na nešto iza oba adaptera (ruter, ISP ili zajednička usluga); "
                "ovo je povezanost, ne dokaz uzroka."))
        else:
            reason = say(L, c.get("reason", ""),
                         "Manje od 60 minuta posmatrano na obje putanje." if "60 minutes" in c.get("reason", "")
                         else f"Različiti verifikovani izvori nisu potvrđeni za obje putanje "
                              f"({ev['distinct_minutes']} od {ev['checked_minutes']} uzorkovanih minuta).")
            self.corr_text.setText(f"{tr(L, 'not_shown')}. {reason}")
        cond = []
        for p, v in r["conditional"].items():
            if v["gateway_loss_minutes"]:
                cond.append(say(
                    L, f"{p}: internet down in {fpct(v['down_rate_given_gateway_loss'], 1)} of the "
                       f"{v['gateway_loss_minutes']} minutes with gateway packet loss, against "
                       f"{fpct(v['down_rate'], 2)} of all observed minutes.",
                    f"{p}: internet nije radio u {fpct(v['down_rate_given_gateway_loss'], 1)} od "
                    f"{v['gateway_loss_minutes']} minuta s gubitkom paketa do gatewaya, prema "
                    f"{fpct(v['down_rate'], 2)} svih posmatranih minuta."))
            else:
                cond.append(say(
                    L, f"{p}: no minute with gateway packet loss; internet down in "
                       f"{fpct(v['down_rate'], 2)} of observed minutes.",
                    f"{p}: nijedna minuta s gubitkom paketa do gatewaya; internet nije radio u "
                    f"{fpct(v['down_rate'], 2)} posmatranih minuta."))
        self.cond_text.setText("\n".join(cond) or DASH)

        raw = r.get("raw") or {}
        span_text = ""
        if raw.get("first_ms"):
            span_text = f"{fdur(raw['end_ms'] - raw['start_ms'])}, {raw['samples']:,} " + say(L, "samples", "uzoraka")
        self.retitle(self.raw_card, tr(L, "raw"), tr(L, "raw_hint", span=span_text or DASH))
        rows, nums = [], []
        for s in raw.get("series", []):
            if not self._selected(s):
                continue
            rows.append((s["path"], kind_name(s["kind"], L), s["target"], f"{s['n']:,}", fms(s["p50"]), fms(s["p90"]),
                         fms(s["p95"]), fms(s["p99"]), fms(s["jitter_ms"])))
            nums.append((None, None, None, s["n"], s["p50"], s["p90"], s["p95"], s["p99"], s["jitter_ms"]))
        self.raw_table.fill(rows, empty=tr(L, "empty"))
        sort_keys(self.raw_table, nums)
        fit_columns(self.raw_table)

        secs = f"{(r.get('compute_ms') or 0) / 1000:.1f} s"
        basis = [say(L, f"Range {fdur(span)} · {r['rollup_rows']:,} minute summaries · computed in {secs}.",
                     f"Period {fdur(span)} · {r['rollup_rows']:,} minutnih sažetaka · izračunato za {secs}.")]
        basis += [note_text(n, L) for n in r.get("notes") or []]
        self.basis.setText("\n".join(basis))


# ----------------------------------------------------------------- Reliability
class ReliabilityPage(_StatsPage):
    title_key = "reliability"
    hint_key = "reliability_hint"

    def __init__(self, action, store: Store | None = None):
        super().__init__(action, store)
        self.trading_card, tl = self.card(tr("en", "trading_split"))
        self.trading_label = label("", "muted")
        tl.addWidget(self.trading_label)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        self.split_tiles = {}
        for col, p in enumerate((*PATHS, "System")):
            for row_i, side in enumerate(("inside", "outside")):
                t = Tile()
                self.split_tiles[(side, p)] = t
                grid.addWidget(t, row_i, col)
        tl.addLayout(grid)

        self.periods_card, pl = self.card(tr("en", "periods"))
        self.periods = Table(self._period_headers(), height=6 * 32 + 36, stretch=0)
        self.periods.setSortingEnabled(False)
        pl.addWidget(self.periods)

        self.heat_card, hl = self.card(tr("en", "heat"), tr("en", "heat_hint"))
        self.heat_metric = 0
        self.heat_buttons_box, self.heat_group, self.heat_buttons = segmented(
            list(HEAT_METRICS), self._pick_heat)
        hl.addLayout(self.heat_buttons_box)
        self.heat = HeatMap()
        hl.addWidget(self.heat)
        self.heat_readout = label("", "muted")
        hl.addWidget(self.heat_readout)
        self.heat.cellFocused.connect(lambda rc: self.heat_readout.setText(self.heat.describe(rc)))

        self.daily_card, dl = self.card(tr("en", "daily"), tr("en", "daily_hint"))
        self.daily_path = 0
        box, self.daily_group, self.daily_buttons = segmented(["Ethernet", "Wi-Fi", "Either path"],
                                                               self._pick_daily)
        dl.addLayout(box)
        self.daily = DailyBars()
        dl.addWidget(self.daily)

        self.base_card, bl = self.card(tr("en", "baselines"), tr("en", "baselines_hint"))
        self.base = Table(self._base_headers(), height=300, stretch=0)
        insertion_order(self.base)
        bl.addWidget(self.base)

        self.dns_card, nl = self.card(tr("en", "dns"))
        self.dns = Table(self._dns_headers(), height=200, stretch=1)
        insertion_order(self.dns)
        nl.addWidget(self.dns)

        row = QHBoxLayout()
        row.setSpacing(14)
        self.wifi_card, wl = panel(tr("en", "wifi"))
        self.wifi_tiles = [Tile() for _ in range(3)]
        tw = QHBoxLayout()
        tw.setSpacing(8)
        for t in self.wifi_tiles:
            tw.addWidget(t)
        wl.addLayout(tw)
        self.ap_hint = label("", "faint", True)
        wl.addWidget(self.ap_hint)
        self.aps = Table(self._ap_headers(), height=150, stretch=0)
        wl.addWidget(self.aps)
        self.eth_card, el = panel(tr("en", "ethernet"))
        self.eth_tiles = [Tile() for _ in range(3)]
        te = QHBoxLayout()
        te.setSpacing(8)
        for t in self.eth_tiles:
            te.addWidget(t)
        el.addLayout(te)
        self.eth_note = label("", "faint", True)
        el.addWidget(self.eth_note)
        el.addStretch()
        row.addWidget(self.wifi_card, 1)
        row.addWidget(self.eth_card, 1)
        self.stack.addLayout(row)

    def _period_headers(self):
        L = self.lang
        return [tr(L, "period"), tr(L, "hours"), "Ethernet", "Wi-Fi", tr(L, "either"), tr(L, "coverage"),
                tr(L, "downtime")]

    def _base_headers(self):
        L = self.lang
        return [tr(L, "series_col"), tr(L, "window"), tr(L, "current"), tr(L, "usual"), tr(L, "spread"),
                tr(L, "z"), tr(L, "indicator"), tr(L, "ewma")]

    def _dns_headers(self):
        L = self.lang
        return [tr(L, "path"), tr(L, "resolver"), tr(L, "success"), tr(L, "failures"), tr(L, "coverage"),
                "p50", "p95", tr(L, "interruptions"), tr(L, "longest")]

    def _ap_headers(self):
        L = self.lang
        return [tr(L, "ap"), tr(L, "samples"), tr(L, "quality")]

    def relabel(self):
        super().relabel()
        L = self.lang
        self.periods.setHorizontalHeaderLabels(self._period_headers())
        self.base.setHorizontalHeaderLabels(self._base_headers())
        self.dns.setHorizontalHeaderLabels(self._dns_headers())
        self.aps.setHorizontalHeaderLabels(self._ap_headers())
        self.retitle(self.trading_card, tr(L, "trading_split"))
        self.retitle(self.periods_card, tr(L, "periods"))
        self.retitle(self.heat_card, tr(L, "heat"), tr(L, "heat_hint"))
        self.retitle(self.daily_card, tr(L, "daily"), tr(L, "daily_hint"))
        self.retitle(self.base_card, tr(L, "baselines"), tr(L, "baselines_hint"))
        self.retitle(self.dns_card, tr(L, "dns"))
        self.retitle(self.wifi_card, tr(L, "wifi"))
        self.retitle(self.eth_card, tr(L, "ethernet"))
        for b, name in zip(self.heat_buttons, HEAT_METRICS):
            b.setText(HEAT_BS.get(name, name) if L == "bs" else name)
        self.daily_buttons[2].setText(tr(L, "either"))

    def _pick_heat(self, i):
        self.heat_metric = i
        self._draw_heat()

    def _pick_daily(self, i):
        self.daily_path = i
        self._draw_daily()

    def _draw_heat(self):
        r = self.store.result
        if not r:
            return
        name = HEAT_METRICS[self.heat_metric]
        grid = r["heat"].get(name)
        for b, metric in zip(self.heat_buttons, HEAT_METRICS):
            b.setVisible(metric in r["heat"])
        if grid is None:
            available = [i for i, m in enumerate(HEAT_METRICS) if m in r["heat"]]
            if available:
                self.heat_metric = available[0]
                self.heat_buttons[available[0]].setChecked(True)
                name = HEAT_METRICS[available[0]]
                grid = r["heat"][name]
        mode = "availability" if name.endswith("internet") or name == "Internet service" else "rate"
        t = r["trading"]
        self.heat.set_data(grid, mode, self.lang, (t["start"], t["end"]))

    def _draw_daily(self):
        r = self.store.result
        if not r:
            return
        path = ("Ethernet", "Wi-Fi", "System")[self.daily_path]
        days = []
        for d in r["daily"]:
            info = d.get(path)
            days.append({"day": d["day"], "label": d["day"][8:10] + "." + d["day"][5:7] + ".",
                         "value": info["availability"] if info else None,
                         "coverage": info["coverage"] if info else None,
                         "down_ms": info["down_ms"] if info else None})
        self.daily_buttons[2].setEnabled(any(d.get("System") for d in r["daily"]))
        self.daily.set_data(days, self.lang)

    def show_result(self, r):
        L = self.lang
        t = r["trading"]
        hours = f"{t['start']:02d}:00–{t['end']:02d}:00"
        self.trading_label.setText(tr(L, "trading", h=hours))
        split = r["trading_split"]
        for (side, p), tile in self.split_tiles.items():
            info = split.get(side, {}).get(p)
            name = (tr(L, "either") if p == "System" else p) + " · " + (
                tr(L, "trading", h=hours) if side == "inside" else ("ostatak dana" if L == "bs" else "rest of day"))
            tile.setVisible(p != "System" or any(split.get(s, {}).get("System") for s in ("inside", "outside")))
            if not info:
                tile.set(name, DASH, tr(L, "unknown"))
                continue
            low = (info["coverage"] or 0) < 80
            tile.set(name, fpct(info["availability"], 3),
                     (tr(L, "insufficient") + " · " if low else "") +
                     f"{tr(L, 'coverage')} {fpct(info['coverage'], 1)} · {tr(L, 'downtime')} {fdur(info['down_ms'])}",
                     C.INK2 if low else tone_for_availability(info["availability"]))

        rows, nums = [], []
        for item in r["periods"]:
            name = PERIOD_BS.get(item["name"], item["name"]) if L == "bs" else item["name"]
            hrs = f"{item['start_hour']:02d}–{item['end_hour']:02d}" + (
                (" · radno" if L == "bs" else " · trading") if item["trading"] else "")
            cov = [item[p]["coverage"] for p in (*PATHS, "System") if item.get(p)]
            down = sum(item[p]["down_ms"] for p in PATHS if item.get(p))
            rows.append((name, hrs, *(fpct(item[p]["availability"], 3) if item.get(p) else DASH
                                      for p in (*PATHS, "System")),
                         fpct(min(cov), 1) if cov else DASH, fdur(down)))
            nums.append((None, None, *((item[p]["availability"] if item.get(p) else None)
                                       for p in (*PATHS, "System")), min(cov) if cov else None, down))
        self.periods.fill(rows, empty=tr(L, "empty"))
        sort_keys(self.periods, nums)
        self.periods.setColumnHidden(4, not any(item.get("System") for item in r["periods"]))

        self._draw_heat()
        self.heat_readout.setText(self.heat.describe(self.heat.focus) or tr(L, "heat_help"))
        self._draw_daily()

        rows, nums = [], []
        for b in r["baselines"]:
            unit = b["unit"]
            fmt = (lambda v: fpct(v, 3)) if unit == "%" else fms
            ind = INDICATOR_BS.get(b["indicator"], b["indicator"]) if L == "bs" else b["indicator"]
            rows.append((series_name(b["series"], L), WINDOW_BS.get(b["window"], b["window"]) if L == "bs"
                         else b["window"], fmt(b["current"]), fmt(b["baseline"]),
                         fnum(b["mad"], 3), fnum(b["z"], 2), ind, fmt(b["ewma"])))
            nums.append((None, b["window_ms"], b["current"], b["baseline"], b["mad"], b["z"], None, b["ewma"]))
        self.base.fill(rows, empty=tr(L, "empty"))
        sort_keys(self.base, nums)
        for i in range(self.base.rowCount()):
            item = self.base.item(i, 6)
            if item is None:
                continue
            text = item.text()
            color = C.BAD if text in ("Worse than usual", INDICATOR_BS["Worse than usual"]) else \
                C.OK if text in ("Better than usual", INDICATOR_BS["Better than usual"]) else \
                C.INK3 if text in ("Insufficient data", INDICATOR_BS["Insufficient data"]) else C.INK2
            item.setForeground(QColor(color))

        rows, nums = [], []
        for s in r["series"]:
            if s["kind"] not in ("dns", "system_dns"):
                continue
            answered = s["ok"] + s["failed"]
            rows.append((s["path"], s["target"], fpct(s["availability"], 3), f"{s['failed']:,} / {answered:,}",
                         fpct(s["coverage"], 1), fms(s["p50"]), fms(s["p95"]), str(s["interruptions"]),
                         fdur(s["longest_ms"]) if s["interruptions"] else DASH))
            nums.append((None, None, s["availability"], s["failed"], s["coverage"], s["p50"], s["p95"],
                         s["interruptions"], s["longest_ms"]))
        self.dns.fill(rows, empty=tr(L, "empty"))
        sort_keys(self.dns, nums)

        wifi = r["paths"].get("Wi-Fi") or {}
        heat = r["heat"].get("Wi-Fi issues")
        issue = _grid_rate(heat)
        raw = r.get("raw") or {}
        self.wifi_tiles[0].set(tr(L, "issue_rate"), fpct(issue, 2),
                               say(L, "internet, gateway, association or signal < 40%",
                                   "internet, gateway, asocijacija ili signal < 40%"))
        self.wifi_tiles[1].set(tr(L, "gw_loss"), fpct(wifi.get("gateway_loss"), 2),
                               say(L, "ICMP to the gateway", "ICMP do gatewaya"))
        roams = raw.get("roams")
        self.wifi_tiles[2].set(tr(L, "roams"), DASH if roams is None else str(roams),
                               (f"{raw['roams_per_hour']:.2f}/h · " if raw.get("roams_per_hour") is not None else "")
                               + say(L, "recent ", "nedavno ") + fdur(raw.get("end_ms", 0) - raw.get("start_ms", 0))
                               + (say(L, f" · {r['roam_minutes']} AP changes (minute summaries)",
                                      f" · {r['roam_minutes']} promjena AP (minutni sažeci)")
                                  if r.get("roam_minutes") else ""))
        aps = raw.get("aps") or []
        self.ap_hint.setText(tr(L, "aps_hint", span=fdur(raw.get("end_ms", 0) - raw.get("start_ms", 0)))
                             if aps else tr(L, "no_ap"))
        self.aps.fill([(a["bssid"], f"{a['samples']:,}",
                        f"{a['quality_min']}–{a['quality_max']}% ({say(L, 'median', 'medijana')} "
                        f"{a['quality_median']:.0f}%)"
                        if a.get("quality_min") is not None else DASH) for a in aps],
                      empty=tr(L, "no_ap"))

        eth = r["paths"].get("Ethernet") or {}
        self.eth_tiles[0].set(tr(L, "link_changes"), DASH if eth.get("link_changes") is None
                              else str(eth.get("link_changes", 0)),
                              say(L, f"{fnum(eth.get('link_changes_per_day'), 2)} per day · minute resolution",
                                  f"{fnum(eth.get('link_changes_per_day'), 2)} dnevno · minutna rezolucija"))
        self.eth_tiles[1].set(tr(L, "errors"), DASH if eth.get("errors_per_hour") is None else f"{eth['errors']:,}",
                              say(L, f"{fnum(eth.get('errors_per_hour'), 2)} per hour (rx + tx error deltas)",
                                  f"{fnum(eth.get('errors_per_hour'), 2)} na sat (rx + tx greške)"))
        self.eth_tiles[2].set(tr(L, "gw_loss"), fpct(eth.get("gateway_loss"), 2),
                              say(L, "ICMP to the gateway", "ICMP do gatewaya"))
        e_issue = _grid_rate(r["heat"].get("Ethernet issues"))
        self.eth_note.setText(f"{tr(L, 'issue_rate')}: {fpct(e_issue, 2)} " + say(
            L, "(internet down, gateway loss, link down or interface errors in the minute).",
            "(internet ne radi, gubitak do gatewaya, veza prekinuta ili greške interfejsa u minuti).")
            if e_issue is not None else "")


def _grid_rate(grid):
    if not grid:
        return None
    bad = total = 0
    for row in grid:
        for cell in row:
            n = cell.get("n") or 0
            if cell.get("value") is not None and n:
                bad += cell["value"] * n / 100.0
                total += n
    return round(bad * 100.0 / total, 4) if total else None


__all__ = ["AnalyticsPage", "ReliabilityPage", "Store", "STORE", "HeatMap", "DailyBars", "range_key"]
