"""Overview page: in five seconds, is the network OK, is POS OK, what is affected, what next.

OverviewPage(action)
    .refresh(view)          update from the view (only values present in the view are shown)
    .set_chart(widget)      lead-supplied interactive chart, placed below the fold
Engineer mode (default): condition metrics, 60/40 topology + diagnosis, path comparison with
gap-aware sparklines, recent incidents / staff reports / changes, chart.
Manager mode (view['mode'] == 'manager'): large plain-language status and three actions.

Laid out for 1366x768 first: metrics, topology and diagnosis fit above the fold with the
Ethernet / Wi-Fi headers visible; it reflows down to 940 px wide and scales up to 4K.
"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QBoxLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QSizePolicy, QStackedWidget, QVBoxLayout, QWidget)

from app.timeutil import duration
from app.ui import icons
from app.ui.i18n import lang_of, state_text, status as status_tr, tr
from app.ui.theme import (C, PATH_COLOR, Card, ClampLabel, ElidedLabel, FitLabel, Pill, Sparkline, caps_font, clock,
                          fmt_ms, fmt_pct, fmt_value, font, label, mix, num, section_label, tone, tone_color, when)
from app.ui.topology import EDGE, NODE, Inspector, TopologyCanvas, edge_state_text, layout_pill

Action = Callable[[str, dict], None]

SERIES = (("gateway", "Gateway RTT", "ms"), ("tcp", "Internet RTT", "ms"), ("dns", "DNS time", "ms"),
          ("loss", "Loss", "%"), ("signal", "Wi-Fi signal", "dBm"), ("throughput", "Throughput", "Mbps"))
# The English caption of a state field can collide with another key ("Unknown" time vs unknown status).
FIELD_KEYS = {"unknown_ms": "field|Unknown"}
WIDE_METRICS = 1000   # page width at which the eight metrics fit on one row
STACK_BELOW = 860     # page width below which topology and diagnosis stack


def _clear(layout) -> None:
    while layout.count():
        it = layout.takeAt(0)
        w = it.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        elif it.layout() is not None:
            _clear(it.layout())


def _dict(x) -> dict:
    return x if isinstance(x, dict) else {}


def short_ago(ms: int | None, now_ms: int | None, lang: str = "en") -> str:
    """'3d 1h ago', '2h 05m ago', '4m ago' — at most two units so it fits a metric tile."""
    if ms is None or now_ms is None:
        return "—"
    d = max(0, now_ms - ms) // 1000
    days, rem = divmod(d, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return tr(lang, "{d}d {h}h ago", d=days, h=hours)
    if hours:
        return tr(lang, "{h}h {m}m ago", h=hours, m=f"{minutes:02d}")
    if minutes:
        return tr(lang, "{m}m ago", m=minutes)
    return tr(lang, "just now")


def _text_of(data: dict) -> str:
    for k in ("title", "summary", "text", "note", "description", "what", "message", "issue", "type", "category"):
        v = data.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    for v in data.values():
        if isinstance(v, str) and v.strip():
            return v.strip()
    return "Record"


def incident_rows(view: dict, limit: int = 5) -> list[tuple[str, str, str, str]]:
    """(tone, title, when, sub) for the newest incidents. Accepts plain incident dicts or records."""
    now = view.get("now_ms")
    lang = lang_of(view)
    rows = []
    for i in (view.get("incidents") or [])[:limit]:
        if not isinstance(i, dict):
            continue
        d = i.get("data") if isinstance(i.get("data"), dict) and "title" not in i else i
        st = str(d.get("status") or "").lower()
        start, end = d.get("start_ms"), d.get("end_ms")
        open_ = end is None and st not in ("resolved", "closed", "ended", "recovered", "insufficient evidence",
                                           "healthy")
        dur = ""
        if isinstance(start, (int, float)):
            dur = duration(max(0, (end or now or start) - start)) + (tr(lang, " · ongoing") if open_ else "")
        sub = " · ".join(x for x in (str(d.get("domain") or ""), dur) if x)
        rows.append(("bad" if open_ else "idle", str(d.get("title") or tr(lang, "Incident")), when(start, now),
                     sub))
    return rows


# ---------------------------------------------------------------- engineer widgets

class Metric(QFrame):
    """Top metric: small caption, large value that shrinks to fit, sub line.

    Colour is reserved for values that need attention; healthy numbers stay white.
    """

    def __init__(self, caption: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setProperty("card", True)
        self.setMinimumWidth(104)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 9, 10, 9)
        lay.setSpacing(1)
        self.caption = ElidedLabel(caption)
        self.caption.setFont(caps_font(10))
        self.caption.setStyleSheet(f"color: {C.INK3};")
        self.value = FitLabel("—", px=23, min_px=14)
        self.sub = ElidedLabel("")
        self.sub.setStyleSheet(f"color: {C.INK3}; font-size: 12px;")
        lay.addWidget(self.caption)
        lay.addWidget(self.value)
        lay.addWidget(self.sub)
        self.setAccessibleName(caption)

    def set_caption(self, caption: str) -> None:
        self.caption.setText(caption)
        self.setAccessibleName(caption)

    def set(self, value: str, sub: str = "", tone_name: str | None = None, tip: str = "") -> None:
        self.value.setText(value)
        col = {"warn": C.WARN, "bad": C.BAD}.get(tone_name or "", C.INK if value != "—" else C.INK3)
        if tone_name == "idle":
            col = C.INK2
        self.value.set_color(col)
        self.sub.setText(sub)
        self.setToolTip(tip)
        self.setAccessibleDescription(f"{value}. {sub}")


class Bullets(QWidget):
    """Bulleted single-line items (full text on hover); expand() shows every item unclamped."""

    def __init__(self, dot: str = C.INK3, parent: QWidget | None = None):
        super().__init__(parent)
        self._dot = dot
        self._all: list[str] = []
        self._limit = 3
        self._expanded = False
        self._labels: list[ClampLabel] = []
        self._sig = None
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(3)

    def set_items(self, items: list[str], limit: int = 3) -> None:
        self._all = [str(x) for x in items if str(x).strip()]
        self._limit = limit
        self._build()

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = expanded
        self._build()

    def _build(self) -> None:
        shown = self._all if self._expanded else self._all[:self._limit]
        sig = (tuple(shown), self._expanded)
        if sig == self._sig:
            return
        self._sig = sig
        _clear(self.lay)
        self._labels = []
        for t in shown:
            row = QHBoxLayout()
            row.setSpacing(7)
            d = QLabel("•")
            d.setStyleSheet(f"color: {self._dot}; font-weight: 700;")
            d.setFixedWidth(8)
            d.setAlignment(Qt.AlignmentFlag.AlignTop)
            row.addWidget(d)
            tl = ClampLabel(t, max_lines=None if self._expanded else 1, px=13, color=C.INK2)
            self._labels.append(tl)
            row.addWidget(tl, 1)
            self.lay.addLayout(row)
        self.setVisible(bool(shown))

    def items(self) -> list[str]:
        """Items currently shown."""
        return list(self._all if self._expanded else self._all[:self._limit])

    def all_items(self) -> list[str]:
        return list(self._all)

    def hidden(self) -> int:
        return 0 if self._expanded else max(0, len(self._all) - self._limit)

    def clamped(self) -> bool:
        return any(lb.is_clamped() for lb in self._labels)


class Diagnosis(Card):
    """What is wrong, who is affected, what to do next, and the evidence. Compact by default."""

    def __init__(self, action: Action):
        super().__init__("Diagnosis", padding=16, spacing=6)
        self._action = action
        self._expanded = False
        self._lang = "en"
        self.confidence = Pill("", "idle", size=11)
        self.header.insertWidget(1, self.confidence)
        b = self.incidents_btn = QPushButton("Incidents")
        b.setProperty("kind", "ghost")
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setToolTip("Open incidents")
        b.clicked.connect(lambda: action("navigate", {"page": "incidents"}))
        self.add_header_widget(b)

        self.headline = ClampLabel("No measurements in this range yet", max_lines=2, px=16,
                                   weight=QFont.Weight.DemiBold, color=C.INK)
        self.body.addWidget(self.headline)
        self.text = ClampLabel("", max_lines=2, px=13, color=C.INK2)
        self.body.addWidget(self.text)

        self.impact_cap = section_label("Affected")
        self.impact = ClampLabel("", max_lines=2, px=13, color=C.INK)
        self.body.addSpacing(2)
        self.body.addWidget(self.impact_cap)
        self.body.addWidget(self.impact)

        self.next = QFrame()
        self.next.setObjectName("next")
        nl = QVBoxLayout(self.next)
        nl.setContentsMargins(12, 7, 12, 9)
        nl.setSpacing(2)
        self.next_cap = section_label("Next action")
        nl.addWidget(self.next_cap)
        self.action_text = ClampLabel("", max_lines=3, px=14, weight=QFont.Weight.DemiBold, color=C.INK)
        nl.addWidget(self.action_text)
        self.body.addSpacing(2)
        self.body.addWidget(self.next)
        self._next_color = ""
        self._style_next(QColor(C.INK3))

        self.ev_cap = section_label("Evidence")
        self.evidence = Bullets(C.ETH)
        self.body.addSpacing(2)
        self.body.addWidget(self.ev_cap)
        self.body.addWidget(self.evidence)
        self.miss_cap = section_label("Not yet known")
        self.missing = Bullets(C.INK3)
        self.body.addWidget(self.miss_cap)
        self.body.addWidget(self.missing)
        self.more = QPushButton("Show all")
        self.more.setProperty("kind", "ghost")
        self.more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more.setStyleSheet("padding: 2px 8px; font-size: 12px;")
        self.more.clicked.connect(lambda: self.set_expanded(not self._expanded))
        self.body.addWidget(self.more, 0, Qt.AlignmentFlag.AlignLeft)
        self.more.hide()
        self.body.addStretch(1)
        self._clamps = ((self.headline, 2), (self.text, 2), (self.impact, 2), (self.action_text, 3))

    def _style_next(self, col: QColor) -> None:
        if col.name() != self._next_color:
            self._next_color = col.name()
            self.next.setStyleSheet(f"#next {{ background: {C.BG1}; border: 1px solid {C.LINE2};"
                                    f" border-left: 3px solid {col.name()}; border-radius: 8px; }}")

    def expanded(self) -> bool:
        return self._expanded

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = expanded
        for lb, n in self._clamps:
            lb.set_max_lines(None if expanded else n)
        self.evidence.set_expanded(expanded)
        self.missing.set_expanded(expanded)
        self._sync_more()

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        self.title_label.setText(tr(lang, "Diagnosis"))
        self.incidents_btn.setText(tr(lang, "Incidents"))
        self.incidents_btn.setToolTip(tr(lang, "Open incidents"))
        self.impact_cap.setText(tr(lang, "Affected"))
        self.next_cap.setText(tr(lang, "Next action"))
        self.ev_cap.setText(tr(lang, "Evidence"))
        self.miss_cap.setText(tr(lang, "Not yet known"))
        self._sync_more()

    def _sync_more(self) -> None:
        hidden = self.evidence.hidden() + self.missing.hidden()
        cut = any(lb.is_clamped() for lb, _ in self._clamps) or self.evidence.clamped() or self.missing.clamped()
        lang = self._lang
        self.more.setText(tr(lang, "Show less") if self._expanded else (
            tr(lang, "Show all (+{n})", n=hidden) if hidden else tr(lang, "Show all")))
        self.more.setVisible(self._expanded or hidden > 0 or cut)

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._sync_more()

    def refresh(self, summary: dict, lang: str = "en") -> None:
        if lang != self._lang:
            self.retranslate(lang)
        cond = summary.get("condition")
        self.headline.setText(str(summary.get("headline") or (tr(lang, "No measurements in this range yet")
                                                              if not cond else status_tr(lang, cond))))
        diag = str(summary.get("diagnosis") or "")
        if not summary:
            diag = tr(lang, "Nothing is concluded until verified checks arrive. Gaps in recording are shown as "
                            "unknown, never as outages.")
        self.text.setText(diag)
        self.text.setVisible(bool(diag))
        conf = str(summary.get("confidence") or "").strip()
        nice = conf.replace("_", " ").capitalize()
        if lang == "bs":
            nice = status_tr(lang, nice).lower()
        self.confidence.set(nice if "confiden" in conf.lower() else
                            tr(lang, "{level} confidence", level=nice) if conf else "",
                            {"high": "ok", "confirmed": "ok", "medium": "warn", "likely": "warn",
                             "probable": "warn"}.get(conf.lower(), "idle"))
        self.confidence.setVisible(bool(conf))
        impact = str(summary.get("impact") or "")
        self.impact.setText(impact)
        self.impact.setVisible(bool(impact))
        self.impact_cap.setVisible(bool(impact))
        self.evidence.set_items(list(summary.get("evidence") or []), limit=3)
        self.ev_cap.setVisible(bool(self.evidence.items()))
        self.missing.set_items(list(summary.get("missing") or []), limit=2)
        self.miss_cap.setVisible(bool(self.missing.items()))
        act = str(summary.get("action") or "")
        self.action_text.setText(act)
        self.next.setVisible(bool(act))
        self._style_next(tone_color(tone(cond)) if cond and tone(cond) != "idle" else QColor(C.INK2))
        self._sync_more()


class PathPanel(Card):
    """Every available field for one path plus gap-aware sparklines."""

    FIELDS = (("verification", "Verification"), ("state", "Site check"), ("discovered_state", "Adapter check"),
              ("name", "Adapter"), ("address", "Address"), ("gateway", "Gateway"), ("dns", "DNS servers"),
              ("dhcp_server", "DHCP server"), ("speed_mbps", "Link speed"), ("mtu", "MTU"),
              ("vpn_active", "VPN active"), ("ssid", "SSID"), ("bssid", "BSSID"), ("rssi_dbm", "Signal"),
              ("quality", "Quality"), ("channel", "Channel"), ("gateway6", "IPv6 gateway"),
              ("gateway_ms", "Gateway RTT"), ("internet_ms", "Internet RTT"), ("dns_ms", "DNS time"),
              ("loss", "Loss"), ("availability", "Availability"), ("coverage", "Coverage"),
              ("observed_ms", "Observed"), ("unknown_ms", "Unknown"), ("down_ms", "Down"),
              ("https", "HTTPS"), ("source", "Probe source"), ("age_s", "Last sample"))
    MONO = frozenset(("address", "gateway", "dns", "bssid", "gateway6", "dhcp_server", "source"))
    STATES = frozenset(("verification", "state", "discovered_state"))

    def __init__(self, path: str):
        super().__init__(padding=16, spacing=10)
        self.path = path
        color = PATH_COLOR[path]
        head = QHBoxLayout()
        head.setSpacing(10)
        ic = QLabel()
        ic.setPixmap(icons.icon("ethernet" if path == "Ethernet" else "wifi", color).pixmap(QSize(18, 18),
                                                                                          self.devicePixelRatioF()))
        head.addWidget(ic)
        t = QLabel(path)
        t.setFont(font(15, QFont.Weight.DemiBold))
        head.addWidget(t)
        self._lang = "en"
        self.pill = Pill("No adapter data", "idle", size=11)
        head.addWidget(self.pill)
        self.adapter = ElidedLabel("")
        self.adapter.setStyleSheet(f"color: {C.INK3}; font-size: 12px;")
        head.addWidget(self.adapter, 1)
        self.body.addLayout(head)
        self.grid_host = QWidget()
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(14)
        self.grid.setVerticalSpacing(5)
        for c in (1, 3):
            self.grid.setColumnStretch(c, 1)
        self.body.addWidget(self.grid_host)
        self.empty = label("No adapter of this type has reported yet.", "faint", wrap=True)
        self.body.addWidget(self.empty)
        self.sparks_cap = section_label("In range")
        self.body.addWidget(self.sparks_cap)
        self.sparks = QGridLayout()
        self.sparks.setHorizontalSpacing(12)
        self.sparks.setVerticalSpacing(4)
        self.sparks.setColumnStretch(1, 1)
        self.body.addLayout(self.sparks)
        self.spark_rows: dict[str, tuple[QLabel, Sparkline, QLabel]] = {}
        for i, (key, cap, unit) in enumerate(SERIES):
            cl = label(cap, "faint")
            cl.setFixedWidth(92)
            sp = Sparkline(color, height=24)
            vl = QLabel("—")
            vl.setFixedWidth(70)
            vl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            vl.setStyleSheet(f"color: {C.INK2}; font-size: 12px;")
            self.sparks.addWidget(cl, i, 0)
            self.sparks.addWidget(sp, i, 1)
            self.sparks.addWidget(vl, i, 2)
            self.spark_rows[key] = (cl, sp, vl)
        self.body.addStretch(1)
        self._sig = None

    @classmethod
    def _fmt(cls, key: str, v, lang: str = "en") -> str:
        if v is None or v == "" or v == [] or v == ():
            return ""
        if key in ("gateway_ms", "internet_ms", "dns_ms"):
            return fmt_ms(v)
        if key == "loss":
            return fmt_pct(v, 2)
        if key in ("availability", "coverage"):
            return fmt_pct(v, 2 if key == "availability" else 1)
        if key in ("observed_ms", "unknown_ms", "down_ms"):
            f = num(v)
            return "" if f is None else ("0s" if f <= 0 else duration(f))
        if key == "speed_mbps":
            return fmt_value(v, "Mbps", 0)
        if key == "rssi_dbm":
            return fmt_value(v, "dBm", 0)
        if key == "quality":
            return fmt_value(v, "%", 0)
        if key == "age_s":
            f = num(v)
            return "" if f is None else (tr(lang, "just now") if f < 2 else
                                         tr(lang, "{n} s ago", n=f"{f:.0f}") if f < 120
                                         else tr(lang, "{n} min ago", n=f"{f / 60:.0f}"))
        if key == "vpn_active":
            return tr(lang, "Yes") if v is True else ""
        if key in cls.STATES:
            return state_text(lang, v)
        if key == "https":
            return status_tr(lang, v)
        if isinstance(v, (list, tuple)):
            return ", ".join(str(x) for x in v)
        if isinstance(v, bool):
            return tr(lang, "Yes") if v else tr(lang, "No")
        return str(v)

    def refresh(self, view: dict) -> None:
        lang = lang_of(view)
        if lang != self._lang:
            self._lang = lang
            self.sparks_cap.setText(tr(lang, "In range"))
            for key, cap, _unit in SERIES:
                self.spark_rows[key][0].setText(tr(lang, cap))
        p = dict(_dict(_dict(view.get("paths")).get(self.path)))
        det = _dict(p.get("details"))
        for k in ("ssid", "bssid", "rssi_dbm", "quality", "channel", "gateway6", "dhcp_server", "mtu", "vpn_active"):
            if k not in p and det.get(k) not in (None, "", []):
                p[k] = det[k]
        if p.get("address") and p.get("prefix"):
            p["address"] = f"{p['address']}/{p['prefix']}"
        absent = p.get("absent") is True
        rows = [] if absent else [(tr(lang, FIELD_KEYS.get(k, cap)), self._fmt(k, p.get(k), lang), k)
                                  for k, cap in self.FIELDS if self._fmt(k, p.get(k), lang)]
        seen = set()
        deduped = []
        for cap, val, k in rows:  # collapse identical state strings into the first one
            if k in self.STATES:
                if val in seen:
                    continue
                seen.add(val)
            deduped.append((cap, val, k))
        rows = deduped
        ver = p.get("verification") or p.get("state")
        sig = (tuple(rows), ver, absent, lang)
        if sig != self._sig:
            self._sig = sig
            _clear(self.grid)
            half = (len(rows) + 1) // 2
            for i, (cap, val, k) in enumerate(rows):
                r, c = (i, 0) if i < half else (i - half, 2)
                kl = label(cap, "faint")
                vl = ElidedLabel(val)
                if k in self.MONO:
                    vl.setFont(font(12, mono=True))
                    vl.setStyleSheet(f"color: {C.INK2};")
                self.grid.addWidget(kl, r, c)
                self.grid.addWidget(vl, r, c + 1)
            self.grid_host.setVisible(bool(rows))
            self.empty.setVisible(not rows)
            if absent:
                self.pill.set(tr(lang, "Not present"), "idle")
                self.empty.setText(tr(lang, "No {path} adapter is present on this PC, so nothing is measured on "
                                            "this path. That is not an outage.", path=self.path))
            elif ver:
                self.pill.set(state_text(lang, ver), tone(ver))
            else:
                self.pill.set(tr(lang, "No adapter data"), "idle")
                self.empty.setText(tr(lang, "No adapter of this type has reported yet."))
            self.adapter.setText("" if absent else str(p.get("description") or ""))
        series = _dict(view.get("series"))
        start, end = view.get("start_ms"), view.get("end_ms")
        any_rows = False
        for key, cap, unit in SERIES:
            cl, sp, vl = self.spark_rows[key]
            pts = _dict(series.get(key)).get(self.path)
            pts = pts if isinstance(pts, (list, tuple)) else []
            sp.set_data(pts, start, end, floor=None if key == "signal" else 0.0)
            show = sp.has_points()
            last = sp.last_value()
            if key == "loss":
                vl.setText(fmt_pct(last, 1))
            elif unit == "ms":
                vl.setText(fmt_ms(last))
            else:
                vl.setText(fmt_value(last, unit, 0 if unit == "dBm" else 1))
            for w in (cl, sp, vl):
                w.setVisible(show)
            any_rows |= show
        self.sparks_cap.setVisible(any_rows)


class RecentList(Card):
    def __init__(self, title: str, page: str, action: Action, empty: str):
        super().__init__(title, padding=16, spacing=8)
        self._page, self._empty_text = page, empty
        self._title_en, self._empty_en, self._lang = title, empty, "en"
        more = self.more_btn = QPushButton("View all")
        more.setProperty("kind", "ghost")
        more.setCursor(Qt.CursorShape.PointingHandCursor)
        more.clicked.connect(lambda: action("navigate", {"page": page}))
        self.add_header_widget(more)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(2)
        self.body.addLayout(self.rows)
        self.body.addStretch(1)
        self._sig = None

    def retranslate(self, lang: str) -> None:
        if lang == self._lang:
            return
        self._lang = lang
        self.title_label.setText(tr(lang, self._title_en))
        self.more_btn.setText(tr(lang, "View all"))
        self._empty_text = tr(lang, self._empty_en)
        self._sig = None

    def set_rows(self, rows: list[tuple[str, str, str, str]]) -> None:
        """rows: (tone, title, right, sub)."""
        sig = tuple(rows)
        if sig == self._sig:
            return
        self._sig = sig
        _clear(self.rows)
        if not rows:
            e = label(self._empty_text, "faint", wrap=True)
            self.rows.addWidget(e)
            return
        for tn, title, right, sub in rows[:5]:
            w = QFrame()
            w.setObjectName("rrow")
            w.setStyleSheet(f"#rrow {{ border-radius: 6px; }} #rrow:hover {{ background: {C.BG3}; }}")
            g = QGridLayout(w)
            g.setContentsMargins(6, 5, 6, 5)
            g.setHorizontalSpacing(9)
            g.setVerticalSpacing(1)
            dot = QLabel()
            dot.setFixedSize(8, 8)
            col = tone_color(tn).name()
            dot.setStyleSheet(f"background: {col}; border-radius: 4px;" if tn != "idle"
                              else f"border: 1.5px solid {C.INK3}; border-radius: 4px;")
            g.addWidget(dot, 0, 0, Qt.AlignmentFlag.AlignVCenter)
            t = ElidedLabel(title)
            g.addWidget(t, 0, 1)
            r = QLabel(right)
            r.setStyleSheet(f"color: {C.INK3}; font-size: 12px;")
            g.addWidget(r, 0, 2)
            if sub:
                s = ElidedLabel(sub)
                s.setStyleSheet(f"color: {C.INK3}; font-size: 12px;")
                g.addWidget(s, 1, 1, 1, 2)
            g.setColumnStretch(1, 1)
            self.rows.addWidget(w)


# ---------------------------------------------------------------- manager widgets

class StatusTile(QFrame):
    def __init__(self, title: str, icon_name: str):
        super().__init__()
        self.setProperty("card", True)
        self.setMinimumHeight(132)
        self.setMinimumWidth(150)
        self._icon, self._tone = icon_name, "idle"
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 16, 14)
        lay.setSpacing(4)
        top = QHBoxLayout()
        self.icon = QLabel()
        self.icon.setFixedSize(28, 28)
        top.addWidget(self.icon)
        top.addStretch(1)
        lay.addLayout(top)
        lay.addStretch(1)
        t = self.title = ElidedLabel(title)
        t.setFont(font(14, QFont.Weight.DemiBold))
        t.setStyleSheet(f"color: {C.INK2};")
        lay.addWidget(t)
        self.status = FitLabel("Not measured", px=24, min_px=15)
        lay.addWidget(self.status)
        self.sub = ElidedLabel("")
        self.sub.setStyleSheet(f"color: {C.INK3}; font-size: 13px;")
        lay.addWidget(self.sub)
        self.set("Not measured", "idle", "")

    def set(self, status: str, tone_name: str, sub: str = "") -> None:
        self._tone = tone_name
        col = {"ok": C.OK, "warn": C.WARN, "bad": C.BAD}.get(tone_name, C.INK3)
        self.status.setText(status)
        self.status.set_color(mix(col, C.INK, 0.15) if tone_name != "idle" else QColor(C.INK2))
        self.sub.setText(sub)
        self.icon.setPixmap(icons.icon(self._icon, col).pixmap(QSize(28, 28), self.devicePixelRatioF()))
        self.setStyleSheet(f"StatusTile {{ border-top: 3px solid {col}; }}")
        self.setAccessibleName(f"{status}. {sub}")

    def status_text(self) -> str:
        return self.status.fullText()

    def tone(self) -> str:
        return self._tone


class ManagerView(QWidget):
    """Large, plain status for the manager: five tiles and three actions."""

    TILES = (("internet", "Internet", "dev-internet"), ("pos", "POS / till", "dev-pos"),
             ("printers", "Receipt printers", "dev-printer"), ("wifi", "Wi-Fi", "wifi"),
             ("recording", "Recording", "record"))

    def __init__(self, action: Action):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 18, 24, 24)
        lay.setSpacing(14)
        self.banner = QFrame()
        self.banner.setObjectName("mbanner")
        bl = QVBoxLayout(self.banner)
        bl.setContentsMargins(22, 16, 22, 16)
        bl.setSpacing(6)
        self.condition = Pill("No data yet", "idle", size=13)
        bl.addWidget(self.condition, 0, Qt.AlignmentFlag.AlignLeft)
        self.headline = ClampLabel("Waiting for the first measurements", max_lines=2, px=26,
                                   weight=QFont.Weight.DemiBold, color=C.INK)
        bl.addWidget(self.headline)
        self.todo = ClampLabel("", max_lines=3, px=16, color=C.INK2)
        bl.addWidget(self.todo)
        lay.addWidget(self.banner)
        self.grid = QGridLayout()
        self.grid.setSpacing(12)
        self.tiles = {k: StatusTile(t, ic) for k, t, ic in self.TILES}
        self._cols = 0
        self._lang = "en"
        self.buttons: list[tuple[QPushButton, str]] = []
        self._reflow(5)
        lay.addLayout(self.grid)
        row = QHBoxLayout()
        row.setSpacing(12)
        for text, ic, kind, name, payload in (
                ("Report a problem", "flag", "primary", "report", {}),
                ("Today's summary", "today", None, "today", {}),
                ("Incidents", "incidents", None, "navigate", {"page": "incidents"})):
            b = QPushButton(text)
            if kind:
                b.setProperty("kind", kind)
            b.setIcon(icons.icon(ic, C.BG0 if kind else C.INK2, C.BG0 if kind else C.INK, 1.9 if kind else 1.6))
            b.setIconSize(QSize(18, 18))
            b.setMinimumHeight(46)
            b.setFont(font(15, QFont.Weight.DemiBold))
            b.setStyleSheet("padding: 8px 20px;")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, n=name, p=payload: action(n, dict(p)))
            self.buttons.append((b, text))
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.recent = RecentList("Recent incidents", "incidents", action, "No incidents in the record.")
        self.recent.setMaximumWidth(760)
        lay.addWidget(self.recent)
        self.updated = label("", "faint")
        lay.addWidget(self.updated)
        lay.addStretch(1)

    def _reflow(self, cols: int) -> None:
        if cols == self._cols:
            return
        self._cols = cols
        for w in self.tiles.values():
            self.grid.removeWidget(w)
        for c in range(5):
            self.grid.setColumnStretch(c, 1 if c < cols else 0)
        for i, w in enumerate(self.tiles.values()):
            self.grid.addWidget(w, i // cols, i % cols)
        self.grid.invalidate()
        self.updateGeometry()

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._reflow(5 if self.width() >= 900 else 3)

    def retranslate(self, lang: str) -> None:
        self._lang = lang
        for (_key, title, _ic), tile in zip(self.TILES, self.tiles.values()):
            tile.title.setText(tr(lang, title))
        for b, text in self.buttons:
            b.setText(tr(lang, text))
        self.recent.retranslate(lang)

    def refresh(self, view: dict) -> None:
        lang = lang_of(view)
        if lang != self._lang:
            self.retranslate(lang)

        def t(text: str, **fmt) -> str:
            return tr(lang, text, **fmt)

        s = _dict(view.get("summary"))
        cond = s.get("condition")
        self.condition.set(status_tr(lang, cond) if cond else t("No data yet"), tone(cond) if cond else "idle")
        self.headline.setText(str(s.get("headline") or t("Waiting for the first measurements")))
        self.todo.setText(str(s.get("action") or ""))
        self.todo.setVisible(bool(s.get("action")))
        col = tone_color(tone(cond)) if cond and tone(cond) != "idle" else QColor(C.LINE3)
        self.banner.setStyleSheet(f"#mbanner {{ background: {C.BG2}; border: 1px solid {C.LINE};"
                                  f" border-left: 4px solid {col.name()}; border-radius: 10px; }}")
        for key in ("internet", "pos", "printers"):
            v = s.get(key)
            if v:
                self.tiles[key].set(status_tr(lang, v), tone(v), "")
            else:
                self.tiles[key].set(t("Not measured"), "idle", t("No check has reported yet"))
        if s.get("internet_ms") is not None and s.get("internet"):
            self.tiles["internet"].sub.setText(t("Response {value}", value=fmt_ms(s.get("internet_ms"))))
        wifi = _dict(_dict(view.get("paths")).get("Wi-Fi"))
        if wifi.get("absent") is True:
            self.tiles["wifi"].set(t("Not present"), "idle", t("This PC has no Wi-Fi adapter"))
        elif wifi:
            ver = wifi.get("verification") or wifi.get("state")
            ok = str(ver).upper() == "VERIFIED" and wifi.get("gateway_ms") is not None
            ssid = _dict(wifi.get("details")).get("ssid") or wifi.get("ssid") or ""
            if ok:
                self.tiles["wifi"].set(status_tr(lang, "Working"), "ok",
                                       t("Connected to {ssid}", ssid=ssid) if ssid else t("Connected"))
            else:
                self.tiles["wifi"].set(state_text(lang, ver or "Unknown"), tone(ver), t("This PC's Wi-Fi check"))
        else:
            self.tiles["wifi"].set(t("Not measured"), "idle", t("No Wi-Fi adapter reported"))
        rec, paused = view.get("recording"), view.get("paused")
        sess = view.get("session_ms")
        if rec:
            sub = t("For {duration}", duration=duration(sess)) if sess is not None else ""
            if paused:
                sub = t("Still recording · screen updates paused")
            self.tiles["recording"].set(t("status|Recording"), "ok", sub)
        elif rec is False:
            self.tiles["recording"].set(t("Stopped"), "bad", t("Nothing is being recorded"))
        else:
            self.tiles["recording"].set(t("Unknown"), "idle", "")
        now = view.get("now_ms")
        self.recent.set_rows(incident_rows(view, 4))
        self.updated.setText(t("Updated {time} Sarajevo time", time=clock(now, True)) if now else "")


# ---------------------------------------------------------------- page

class OverviewPage(QWidget):
    METRICS = (("network", "Network"), ("pos", "POS"), ("availability", "Availability"),
               ("coverage", "Coverage"), ("loss", "Loss"), ("latency", "Internet RTT"),
               ("active", "Active incidents"), ("outage", "Last outage"))

    def __init__(self, action: Action, parent: QWidget | None = None):
        super().__init__(parent)
        self._action = action
        self._view: dict = {}
        self._chart: QWidget | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.modes = QStackedWidget()
        outer.addWidget(self.modes)

        # engineer
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll = scroll
        body = QWidget()
        body.setObjectName("ovbody")
        body.setStyleSheet(f"#ovbody {{ background: {C.BG1}; }}")
        lay = QVBoxLayout(body)
        lay.setContentsMargins(18, 12, 18, 20)
        lay.setSpacing(12)

        self.metric_grid = QGridLayout()
        self.metric_grid.setSpacing(10)
        self.metrics: dict[str, Metric] = {key: Metric(cap) for key, cap in self.METRICS}
        self._metric_cols = 0
        self._reflow_metrics(8)
        lay.addLayout(self.metric_grid)

        self.main = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.main.setSpacing(12)
        self.topo_card = Card("Topology", padding=10, spacing=6)
        self.topo_card.header.setContentsMargins(6, 0, 0, 0)
        self.layout_pill = Pill("Planned layout", "idle", size=11)
        self.topo_card.header.insertWidget(1, self.layout_pill)
        self._lang = "en"
        full = self.open_btn = QPushButton("Open")
        full.setProperty("kind", "ghost")
        full.setIcon(icons.icon("arrow-right"))
        full.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        full.setCursor(Qt.CursorShape.PointingHandCursor)
        full.setToolTip("Open the full topology")
        full.clicked.connect(lambda: action("navigate", {"page": "topology"}))
        self.topo_card.add_header_widget(full)
        self.canvas = TopologyCanvas(compact=True)
        self.topo_card.body.addWidget(self.canvas, 1)
        self.inspect = QFrame()
        self.inspect.setProperty("inset", True)
        il = QHBoxLayout(self.inspect)
        il.setContentsMargins(12, 6, 6, 6)
        il.setSpacing(10)
        self.inspect_title = QLabel("")
        self.inspect_title.setFont(font(13, QFont.Weight.DemiBold))
        self.inspect_pill = Pill("", "idle", size=11)
        self.inspect_text = ElidedLabel("")
        self.inspect_text.setStyleSheet(f"color: {C.INK2};")
        self.inspect_go = QPushButton("Details")
        self.inspect_go.setProperty("kind", "ghost")
        self.inspect_go.setCursor(Qt.CursorShape.PointingHandCursor)
        self.inspect_go.clicked.connect(self._open_selected)
        close = self.inspect_close = QPushButton()
        close.setProperty("kind", "ghost")
        close.setIcon(icons.icon("close"))
        close.setIconSize(QSize(14, 14))
        close.setFixedSize(26, 26)
        close.setToolTip("Close")
        close.setAccessibleName("Close inspector")
        close.clicked.connect(lambda: (self.canvas.select(None, emit=False), self._on_select("")))
        for w in (self.inspect_title, self.inspect_pill):
            il.addWidget(w)
        il.addWidget(self.inspect_text, 1)
        il.addWidget(self.inspect_go)
        il.addWidget(close)
        self.inspect.hide()
        self.topo_card.body.addWidget(self.inspect)
        self._hidden_inspector = Inspector(action)  # reuses the page routing for "Details"
        self._hidden_inspector.hide()
        self.main.addWidget(self.topo_card, 3)
        self.diagnosis = Diagnosis(action)
        self.main.addWidget(self.diagnosis, 2)
        lay.addLayout(self.main)

        self.cmp_cap = section_label("Ethernet vs Wi-Fi")
        lay.addWidget(self.cmp_cap)
        cmp_row = QHBoxLayout()
        cmp_row.setSpacing(12)
        self.panels = {p: PathPanel(p) for p in ("Ethernet", "Wi-Fi")}
        for p in self.panels.values():
            cmp_row.addWidget(p, 1)
        lay.addLayout(cmp_row)

        self.recent_cap = section_label("Recent")
        lay.addWidget(self.recent_cap)
        rec_row = QHBoxLayout()
        rec_row.setSpacing(12)
        self.recent_incidents = RecentList("Incidents", "incidents", action, "No incidents in the record.")
        self.recent_staff = RecentList("Staff reports", "staff", action, "No staff reports yet. Use "
                                       "“Report a problem” when staff notice something.")
        self.recent_changes = RecentList("Changes", "changes", action, "No changes logged.")
        for w in (self.recent_incidents, self.recent_staff, self.recent_changes):
            rec_row.addWidget(w, 1)
        lay.addLayout(rec_row)

        self.chart_cap = section_label("Timeline")
        self.chart_card = Card(padding=12)
        self.chart_cap.hide()
        self.chart_card.hide()
        lay.addWidget(self.chart_cap)
        lay.addWidget(self.chart_card)
        lay.addStretch(1)
        scroll.setWidget(body)
        self.modes.addWidget(scroll)

        self.manager = ManagerView(action)
        mscroll = QScrollArea()
        mscroll.setWidgetResizable(True)
        mscroll.setFrameShape(QFrame.Shape.NoFrame)
        mscroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        mscroll.setWidget(self.manager)
        self.modes.addWidget(mscroll)
        self.canvas.selected.connect(self._on_select)
        self.canvas.activated.connect(lambda nid: action("navigate", {"page": NODE[nid].page}))

    # -- responsive
    def _reflow_metrics(self, cols: int) -> None:
        if cols == self._metric_cols:
            return
        self._metric_cols = cols
        for m in self.metrics.values():
            self.metric_grid.removeWidget(m)
        for c in range(8):
            self.metric_grid.setColumnStretch(c, 1 if c < cols else 0)
        for i, m in enumerate(self.metrics.values()):
            self.metric_grid.addWidget(m, i // cols, i % cols)
        self.metric_grid.invalidate()

    def metric_columns(self) -> int:
        return self._metric_cols

    def stacked(self) -> bool:
        return self.main.direction() == QBoxLayout.Direction.TopToBottom

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        w = self.width()
        self._reflow_metrics(8 if w >= WIDE_METRICS else 4)
        want = QBoxLayout.Direction.TopToBottom if w < STACK_BELOW else QBoxLayout.Direction.LeftToRight
        if self.main.direction() != want:
            self.main.setDirection(want)

    def _retranslate(self, lang: str) -> None:
        self._lang = lang
        for (key, cap), m in zip(self.METRICS, self.metrics.values()):
            m.set_caption(tr(lang, cap))
        self.topo_card.title_label.setText(tr(lang, "Topology"))
        self.open_btn.setText(tr(lang, "Open"))
        self.open_btn.setToolTip(tr(lang, "Open the full topology"))
        self.inspect_go.setText(tr(lang, "Details"))
        self.inspect_close.setToolTip(tr(lang, "Close"))
        self.inspect_close.setAccessibleName(tr(lang, "Close inspector"))
        self.cmp_cap.setText(tr(lang, "Ethernet vs Wi-Fi"))
        self.recent_cap.setText(tr(lang, "Recent"))
        self.chart_cap.setText(tr(lang, "Timeline"))
        self.canvas.setAccessibleName(tr(lang, "Site topology map"))
        for w in (self.recent_incidents, self.recent_staff, self.recent_changes):
            w.retranslate(lang)

    # -- contract
    def set_chart(self, widget: QWidget) -> None:
        if self._chart is not None and self._chart is not widget:
            self.chart_card.body.removeWidget(self._chart)
            self._chart.setParent(None)
        self._chart = widget
        widget.setMinimumHeight(max(widget.minimumHeight(), 320))
        self.chart_card.body.addWidget(widget)
        self.chart_card.show()
        self.chart_cap.show()

    def is_manager(self) -> bool:
        return self.modes.currentIndex() == 1

    def refresh(self, view: dict) -> None:
        self._view = view = view if isinstance(view, dict) else {}
        lang = lang_of(view)
        if lang != self._lang:
            self._retranslate(lang)

        def t(text: str, **fmt) -> str:
            return tr(lang, text, **fmt)

        manager = view.get("mode") == "manager"
        self.modes.setCurrentIndex(1 if manager else 0)
        if manager:
            self.manager.refresh(view)
            return
        s = _dict(view.get("summary"))
        now = view.get("now_ms")
        cond = s.get("condition")
        self.metrics["network"].set(status_tr(lang, cond) if cond else "—", t("Overall condition"),
                                    tone(cond) if cond else None, str(s.get("headline") or ""))
        pos = s.get("pos")
        self.metrics["pos"].set(status_tr(lang, pos) if pos else "—",
                                t("Till / payments") if pos else t("Not measured"), tone(pos) if pos else None)
        av = num(s.get("availability"))
        self.metrics["availability"].set(fmt_pct(av, 2), t("Of measured time"),
                                         None if av is None else "ok" if av >= 99.9 else "warn" if av >= 99 else "bad",
                                         t("Share of measured time the service was usable"))
        cov = num(s.get("coverage"))
        self.metrics["coverage"].set(fmt_pct(cov, 1), t("Time with data"),
                                     None if cov is None else "ok" if cov >= 95 else "warn",
                                     t("Share of the range actually measured. Gaps are unknown, not outages."))
        loss = num(s.get("loss"))
        self.metrics["loss"].set(fmt_pct(loss, 2), t("Packets lost"),
                                 None if loss is None else "ok" if loss < 1 else "warn" if loss < 5 else "bad")
        lat = num(s.get("internet_ms"))
        self.metrics["latency"].set(fmt_ms(lat), t("To the Internet"),
                                    None if lat is None else "ok" if lat < 80 else "warn" if lat < 200 else "bad")
        raw = s.get("active")
        active = raw if isinstance(raw, int) and not isinstance(raw, bool) else None
        self.metrics["active"].set("—" if active is None else str(active),
                                   t("Open now") if active is not None else "",
                                   None if active is None else "bad" if active else "ok")
        raw = s.get("last_outage_ms")
        lo = raw if isinstance(raw, int) and not isinstance(raw, bool) else None
        known = "last_outage_ms" in s
        self.metrics["outage"].set(short_ago(lo, now, lang) if lo else (t("None") if known else "—"),
                                   when(lo, now) if lo else t("In recorded data") if known else "",
                                   None, t("Start of the most recent confirmed outage (Sarajevo time)"))
        self.canvas.set_view(view)
        ev = self.canvas.evaluation()
        self.layout_pill.set(*layout_pill(ev))
        if self.canvas.selection():
            self._on_select(self.canvas.selection())
        self.diagnosis.refresh(s, lang)
        for p in self.panels.values():
            p.refresh(view)
        self._recent(view)

    # -- internals
    def _on_select(self, item: str) -> None:
        ev = self.canvas.evaluation()
        if not item:
            self.inspect.hide()
            return
        self._hidden_inspector.show_item(item, ev, self._view)
        lang = ev.get("lang", "en")
        if item in ev["nodes"]:
            n = NODE[item]
            st = ev["nodes"][item]
            self.inspect_title.setText(tr(lang, n.title))
            self.inspect_pill.set(st["status"], st["tone"])
            facts = [f"{k} {v}" for k, v in st["facts"][:3]]
            self.inspect_text.setText(" · ".join(facts) or tr(lang, n.subtitle))
        else:
            e = EDGE[item]
            st = ev["edges"][item]
            self.inspect_title.setText(f"{tr(lang, NODE[e.a].short)} → {tr(lang, NODE[e.b].short)}")
            self.inspect_pill.set(edge_state_text(lang, st["state"]),
                                  {"verified": "ok", "failing": "bad"}.get(st["state"], "idle"))
            self.inspect_text.setText(" · ".join(x for x in (e.label or tr(lang, e.medium), st["reason"]) if x))
        self.inspect.show()

    def _open_selected(self) -> None:
        self._hidden_inspector.open_related()

    def _recent(self, view: dict) -> None:
        now = view.get("now_ms")
        self.recent_incidents.set_rows(incident_rows(view))
        for widget, key in ((self.recent_staff, "staff"), (self.recent_changes, "changes")):
            rows = []
            for r in (view.get(key) or [])[:5]:
                if not isinstance(r, dict):
                    continue
                data = _dict(r.get("data"))
                who = str(data.get("by") or data.get("who") or data.get("author") or data.get("staff") or "")
                area = str(data.get("area") or data.get("device") or data.get("category") or "")
                sub = " · ".join(x for x in (who, area) if x and x != _text_of(data))
                sev = data.get("severity") or data.get("impact")
                tn = tone(sev) if sev else ("info" if key == "changes" else "idle")
                text = _text_of(data)
                rows.append((tn, tr(lang_of(view), "Record") if text == "Record" else text,
                             when(r.get("ts_ms"), now), sub))
            widget.set_rows(rows)
