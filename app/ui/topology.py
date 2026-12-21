"""Site topology: planned layout of Vera Italia with live verification overlaid.

The drawn layout is the *planned* cabling. A link is drawn solid only when a live,
VERIFIED measurement from this PC proves traffic crossed it while view['onsite'] is True.
Nothing else implies being on site: not settings['external'] (that only enables optional
public checks) and not settings['site_confirmed'] (an operator confirmation, used here for
wording only). Outside the site, or when the site is unknown, every link stays dashed.

A device that answers ICMP is shown as "Replied" (the reply is real), but its link stays
dashed unless the probe itself was VERIFIED.

A link's physical cabling is only called confirmed when the operator listed its edge id in
settings['confirmed_links']. Edge ids:
    wan, lan1, lan2, sw_ap, sw_printers, sw_pos, sw_dock, air, usb

Public API
    TopologyPage(action)          full page: canvas + inspector, .refresh(view)
    TopologyCanvas(parent)        reusable painted widget: .set_view(view), .select(id), signal selected(str)
    Inspector(action)             details panel for a node or link
    evaluate(view) -> dict        pure function: node/edge states and evidence
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPainterPathStroker, QPen
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy,
                               QVBoxLayout, QWidget)

from app.ui import icons
from app.ui.i18n import lang_of, status as status_tr, state_text, tr
from app.ui.theme import (C, PATH_COLOR, Card, ElidedLabel, Pill, ago, alpha, caps_font, clock, fmt_ms, fmt_pct,
                          font, label, mix, tone, tone_color)

Action = Callable[[str, dict], None]


@dataclass(frozen=True)
class Node:
    id: str
    title: str
    short: str      # exact short label for compact widths
    subtitle: str
    sub_short: str
    icon: str
    x: float        # top-down layout (tall canvases)
    y: float
    hx: float       # left-to-right layout (wide, compact canvases)
    hy: float
    page: str
    zone: str       # 'cloud' | 'site' | 'station'


@dataclass(frozen=True)
class Edge:
    id: str
    a: str
    b: str
    label: str
    short: str
    path: str  # 'Ethernet' | 'Wi-Fi' | 'Internet' | 'device'
    wireless: bool = False
    medium: str = ""


NODES: tuple[Node, ...] = (
    Node("internet", "Internet", "Internet", "ISP uplink", "ISP", "dev-internet",
         0.5, 0.0, 0.0, 0.5, "reliability", "cloud"),
    Node("ont", "Huawei HG8247U", "Huawei", "ISP ONT / router", "ONT / router", "dev-ont",
         0.5, 0.25, 0.25, 0.5, "router", "site"),
    Node("lan_switch", "Existing switch", "Switch", "On LAN1", "LAN1", "dev-lan-switch",
         0.25, 0.5, 0.5, 1 / 6, "devices", "site"),
    Node("tl_switch", "TL-SG105E", "TL-SG105E", "25 m CAT6 run", "25 m CAT6", "dev-switch",
         0.75, 0.5, 0.5, 5 / 6, "switch", "site"),
    Node("ap", "Access points", "APs", "Restaurant Wi-Fi", "Wi-Fi", "dev-ap",
         0.125, 0.75, 0.75, 0.0, "wifi", "site"),
    Node("printers", "Receipt printers", "Printers", "Kitchen / bar", "Receipt", "dev-printer",
         0.375, 0.75, 0.75, 1 / 3, "devices", "site"),
    Node("pos", "POS terminal", "POS", "Till", "Till", "dev-pos",
         0.625, 0.75, 0.75, 2 / 3, "devices", "site"),
    Node("dock", "Surface dock", "Dock", "Ethernet adapter", "Ethernet", "dev-dock",
         0.875, 0.75, 0.75, 1.0, "ethernet", "site"),
    Node("laptop", "VERA laptop", "Laptop", "This PC", "This PC", "dev-laptop",
         0.5, 1.0, 1.0, 0.5, "health", "station"),
)
EDGES: tuple[Edge, ...] = (
    Edge("wan", "internet", "ont", "WAN", "WAN", "Internet", medium="ISP fibre"),
    Edge("lan1", "ont", "lan_switch", "LAN1", "LAN1", "Wi-Fi", medium="Existing cabling"),
    Edge("lan2", "ont", "tl_switch", "LAN2 · 25 m CAT6", "LAN2", "Ethernet",
         medium="25 m CAT6 · TL-SG105E port 1"),
    Edge("sw_ap", "lan_switch", "ap", "", "", "Wi-Fi", medium="Existing cabling"),
    Edge("sw_printers", "lan_switch", "printers", "", "", "device", medium="Existing cabling"),
    Edge("sw_pos", "tl_switch", "pos", "", "", "device", medium="Patch cable · TL-SG105E port 2"),
    Edge("sw_dock", "tl_switch", "dock", "", "", "Ethernet", medium="Patch cable · TL-SG105E port 3"),
    Edge("air", "ap", "laptop", "Wi-Fi", "Wi-Fi", "Wi-Fi", wireless=True, medium="Wireless"),
    Edge("usb", "dock", "laptop", "Dock", "Dock", "Ethernet", medium="USB-C"),
)
NODE = {n.id: n for n in NODES}
EDGE = {e.id: e for e in EDGES}
EDGE_IDS = tuple(e.id for e in EDGES)
PATH_EDGES = {"Ethernet": ("lan2", "sw_dock", "usb"), "Wi-Fi": ("lan1", "sw_ap", "air")}
ROLE_NODE = {"pos": "pos", "printer": "printers", "ap": "ap"}
FRESH_S = 30
HARD_FAIL = frozenset(("TIMEOUT", "HOST_UNREACHABLE", "NETWORK_UNREACHABLE", "CONNECTION_REFUSED"))
UNKNOWN_OUTCOMES = frozenset(("SELF_ASSIGNED_ADDRESS", "INTERFACE_UNAVAILABLE", "PERMISSION_DENIED", "PROBE_ERROR",
                              "TARGET_UNVERIFIED", "MONITORING_GAP"))


# ---------------------------------------------------------------- evaluation (pure)

def _dict(x) -> dict:
    return x if isinstance(x, dict) else {}


def _list(x) -> list:
    return list(x) if isinstance(x, (list, tuple)) else []


def _role(value) -> str:
    """'Kitchen printer' -> 'printer', 'POS' -> 'pos', 'AP' -> 'ap'; anything else lower-cased."""
    v = str(value or "").strip().lower()
    if "print" in v:
        return "printer"
    if v == "pos" or v.startswith("pos ") or v in ("till", "cash register", "kasa"):
        return "pos"
    if v in ("ap", "aps", "access point", "access points", "wi-fi ap", "wifi ap"):
        return "ap"
    return v


def _path_state(p: dict) -> dict:
    """Live evidence for one measurement path from the view's paths[...] dict."""
    ver = str(p.get("verification") or "").upper()
    age = p.get("age_s")
    fresh = age is None or (isinstance(age, (int, float)) and not isinstance(age, bool) and age <= FRESH_S)
    verified = ver == "VERIFIED" and fresh
    return {
        "verified": verified,
        "gateway": verified and p.get("gateway_ms") is not None,
        "internet": verified and p.get("internet_ms") is not None,
        "gateway_missing": False,
        "wrong_network": "WRONG_NETWORK" in (ver, str(p.get("state") or "").upper()),
        "present": bool(p),
    }


def _gateway_failed(view: dict, path: str) -> bool:
    """Explicit evidence only: the newest gateway probe on this path is a VERIFIED baseline failure."""
    rows = [s for s in _list(view.get("latest")) if isinstance(s, dict) and s.get("kind") == "gateway"
            and s.get("path") == path and isinstance(s.get("finished_ms"), int)]
    if not rows:
        return False
    s = max(rows, key=lambda r: r["finished_ms"])
    return s.get("verification") == "VERIFIED" and bool(s.get("baseline")) and s.get("outcome") in HARD_FAIL


def _device_evidence(view: dict) -> dict[str, dict]:
    """Per role: replies (real, any verification), verified successes and verified failures."""
    out: dict[str, dict] = {}
    roles = {}
    for d in _list(_dict(view.get("settings")).get("devices")) + _list(view.get("devices")):
        if isinstance(d, dict) and d.get("id") is not None:
            roles[str(d["id"])] = d.get("role")
    for s in _list(view.get("latest")):
        if not isinstance(s, dict) or s.get("kind") != "device":
            continue
        role = _role(_dict(s.get("details")).get("role") or roles.get(str(s.get("target"))))
        if not role:
            continue
        replied = s.get("outcome") == "SUCCESS"
        verified = s.get("verification") == "VERIFIED"
        failed = (not replied and s.get("outcome") in HARD_FAIL and bool(s.get("baseline", True))
                  and s.get("verification") in ("VERIFIED", "PARTIALLY_VERIFIED"))
        cur = out.setdefault(role, {"replied": 0, "verified": 0, "failed": 0, "verified_failed": 0,
                                    "latest_ms": None, "latency": None})
        cur["replied"] += replied
        cur["verified"] += replied and verified
        cur["failed"] += failed
        cur["verified_failed"] += failed and verified
        t = s.get("finished_ms")
        if isinstance(t, int) and (cur["latest_ms"] is None or t > cur["latest_ms"]):
            cur["latest_ms"] = t
        if replied and s.get("latency_ms") is not None:
            cur["latency"] = s.get("latency_ms")
    return out


def _device_statuses(view: dict) -> dict[str, list[str]]:
    """Lead-computed device status strings ('Reachable', 'No reply', ...) grouped by role."""
    out: dict[str, list[str]] = {}
    for d in _list(view.get("devices")):
        if isinstance(d, dict) and d.get("status"):
            out.setdefault(_role(d.get("role")), []).append(str(d["status"]))
    return out


def evaluate(view: dict | None) -> dict:
    """Return node and edge states for a view.

    Edge state: 'verified' (solid), 'failing' (a verified probe failed across it), 'planned' (dashed).
    Node: status (full), short (compact), tone, facts, evidence, devices.
    """
    view = view if isinstance(view, dict) else {}
    lang = lang_of(view)

    def t(text: str, **fmt) -> str:
        return tr(lang, text, **fmt)

    settings = _dict(view.get("settings"))
    summary = _dict(view.get("summary"))
    paths = _dict(view.get("paths"))
    on_site = view.get("onsite") is True
    site_confirmed = settings.get("site_confirmed") is True
    confirmed_links = {str(x) for x in _list(settings.get("confirmed_links"))} & set(EDGE)
    confirmed = confirmed_links == set(EDGE)
    ps = {name: _path_state(_dict(paths.get(name))) for name in ("Ethernet", "Wi-Fi")}
    for name in ps:
        ps[name]["gateway_missing"] = (ps[name]["verified"] and not ps[name]["gateway"]
                                       and _gateway_failed(view, name))
    wrong = any(s["wrong_network"] for s in ps.values())
    dev = _device_evidence(view)
    dev_status = _device_statuses(view)
    now = view.get("now_ms")

    if on_site:
        site = "on"
        site_note = t("On site · live checks overlaid")
        site_detail = t("On site: live, verified checks from this PC are drawn over the planned layout. "
                        "A solid line means traffic was proven to cross it.")
    elif wrong or (view.get("onsite") is False and site_confirmed):
        site = "off"
        site_note = t("Outside site · nothing here is verified")
        site_detail = t("This PC is on a different network, so no restaurant device or cable can be "
                        "verified from here. Any figures describe this PC's current network only.")
    else:
        site = "unknown"
        site_note = t("Site not confirmed · planned only")
        site_detail = t("The restaurant network has not been confirmed, so the layout is shown as planned "
                        "and nothing on it is marked verified.")

    edges: dict[str, dict] = {e.id: {"state": "planned", "path": e.path,
                                     "reason": t("Planned link. No live evidence for it from this PC.")}
                              for e in EDGES}
    if on_site:
        for name, ids in PATH_EDGES.items():
            s = ps[name]
            for eid in ids:
                if s["gateway"]:
                    edges[eid].update(state="verified", reason=t(
                        "{path} probes from this PC reached the gateway with a verified source binding.",
                        path=name))
                elif s["gateway_missing"]:
                    edges[eid].update(state="failing", reason=t(
                        "{path} is bound and verified but the gateway did not answer. "
                        "The failing hop on this path is not localised.", path=name))
        if any(ps[n]["internet"] for n in ps):
            via = ", ".join(n for n in ps if ps[n]["internet"])
            edges["wan"].update(state="verified",
                                reason=t("Verified Internet checks succeeded via {paths}.", paths=via))
        elif any(ps[n]["gateway"] for n in ps) and tone(summary.get("internet")) == "bad":
            edges["wan"].update(state="failing", reason=t(
                "Gateway answers but Internet checks fail: the fault is beyond the gateway."))
        for role, eid, word in (("pos", "sw_pos", "POS"), ("printer", "sw_printers", "Printer")):
            d = dev.get(role)
            if not d:
                continue
            lower = word if word == "POS" else word.lower()
            if d["verified"]:
                edges[eid].update(state="verified", reason=t(
                    "{device} probe succeeded with a verified source binding {when}.", device=t(word),
                    when=ago_tr(lang, d["latest_ms"], now)))
            elif d["verified_failed"]:
                edges[eid].update(state="failing", reason=t(
                    "Verified {device} probes are failing; the device or its cable may be down.", device=t(lower)))
            elif d["replied"]:
                edges[eid]["reason"] = t("The {device} replied to this PC. The probe's source binding is only "
                                         "partially verified, so the link stays planned.", device=t(lower))

    def node_state(nid: str) -> dict:
        facts: list[tuple[str, str]] = []
        evidence: list[str] = []
        status, short, tn = t("Not measured"), "", "idle"
        if nid == "internet":
            s = summary.get("internet")
            if s:
                status, short, tn = status_tr(lang, s), status_tr(lang, s), tone(s)
            if summary.get("internet_ms") is not None:
                facts.append((t("Internet RTT"), fmt_ms(summary.get("internet_ms"))))
            if summary.get("loss") is not None:
                facts.append((t("Loss"), fmt_pct(summary.get("loss"), 2)))
            if not on_site and s and tn != "idle":
                evidence.append(t("Measured from this PC's current network, not from the restaurant line."))
        elif nid == "laptop":
            bound = [p for p in ps if ps[p]["verified"]]
            if wrong:
                status, short, tn = t("On a different network"), t("Other network"), "warn"
            elif len(bound) == 2:
                status, short, tn = t("Verified on Ethernet + Wi-Fi"), t("Both verified"), "ok"
            elif bound:
                status, short, tn = t("Verified on {path}", path=bound[0]), status_tr(lang, "Verified"), "ok"
            elif any(ps[p]["present"] for p in ps):
                status, short, tn = t("Adapters found, not verified"), status_tr(lang, "Unverified"), "warn"
            for name in ("Ethernet", "Wi-Fi"):
                p = _dict(paths.get(name))
                if p:
                    facts.append((name, state_text(lang, p.get("verification") or p.get("state")) or "—"))
        elif not on_site:
            status = t("Not measured here") if site == "off" else t("Not measured")
        elif nid == "ont":
            gw = [p for p in ps if ps[p]["gateway"]]
            if gw:
                status, short, tn = t("Gateway answers"), t("Answers"), "ok"
                for p in gw:
                    facts.append((t("Gateway via {path}", path=p), fmt_ms(_dict(paths.get(p)).get("gateway_ms"))))
            elif any(ps[p]["gateway_missing"] for p in ps):
                status, short, tn = t("Gateway not answering"), status_tr(lang, "No reply"), "bad"
        elif nid in ("pos", "printers", "ap"):
            role = {"pos": "pos", "printers": "printer", "ap": "ap"}[nid]
            d = dev.get(role)
            states = dev_status.get(role, [])
            text = summary.get(nid) if nid in ("pos", "printers") else None
            if "No reply" in states or (d and d["failed"] and not d["replied"]):
                status, short, tn = status_tr(lang, "No reply"), status_tr(lang, "No reply"), "bad"
            elif (d and d["replied"]) or (states and all(s == "Reachable" for s in states)):
                status, short, tn = status_tr(lang, "Replied"), status_tr(lang, "Replied"), "ok"
            elif text:
                status, short, tn = status_tr(lang, text), status_tr(lang, text), tone(text)
            if nid == "ap" and tn == "idle" and ps["Wi-Fi"]["gateway"]:
                status, short, tn = t("Carrying this PC's Wi-Fi"), t("In path"), "ok"
            if d:
                if d["latency"] is not None:
                    facts.append((t("Response"), fmt_ms(d["latency"])))
                facts.append((t("Last probe"), ago_tr(lang, d["latest_ms"], now)))
                if d["replied"]:
                    facts.append((t("Source binding"), status_tr(
                        lang, "Verified" if d["verified"] else "Partially verified")))
        elif nid in ("lan_switch", "tl_switch", "dock"):
            name = "Wi-Fi" if nid == "lan_switch" else "Ethernet"
            if ps[name]["gateway"]:
                status, short, tn = t("Carrying {path} traffic", path=name), t("In path"), "ok"
            elif ps[name]["gateway_missing"]:
                status, short, tn = t("{path} path failing", path=name), t("Path failing"), "bad"
        devices = [d for d in _list(view.get("devices")) or _list(settings.get("devices"))
                   if isinstance(d, dict) and ROLE_NODE.get(_role(d.get("role"))) == nid]
        return {"status": status, "short": short or status, "tone": tn, "facts": facts, "evidence": evidence,
                "devices": [{k: d.get(k) for k in ("id", "name", "role", "address", "connection", "status")}
                            for d in devices]}

    return {"lang": lang, "site": site, "site_note": site_note, "site_detail": site_detail, "confirmed": confirmed,
            "confirmed_links": confirmed_links, "nodes": {n.id: node_state(n.id) for n in NODES}, "edges": edges}


def ago_tr(lang: str, ms, now_ms) -> str:
    """ago() with the 'just now' / 'ago' words localised."""
    text = ago(ms, now_ms)
    if lang != "bs":
        return text
    if text == "just now":
        return tr(lang, "just now")
    return "prije " + text[:-4] if text.endswith(" ago") else text


def layout_pill(ev: dict) -> tuple[str, str]:
    lang = ev.get("lang", "en")
    links = ev.get("confirmed_links") or set()
    if ev.get("confirmed"):
        return tr(lang, "Cabling confirmed"), "ok"
    if links:
        return tr(lang, "{n}/{m} links confirmed", n=len(links), m=len(EDGES)), "idle"
    return tr(lang, "Planned layout"), "idle"


# ---------------------------------------------------------------- canvas

class TopologyCanvas(QWidget):
    """Painted, scalable map. Wide canvases flow left to right, tall ones top down.

    Click, or focus and use the arrow keys; Enter opens the related page; Esc clears.
    """

    selected = Signal(str)
    activated = Signal(str)

    def __init__(self, parent: QWidget | None = None, compact: bool = False):
        super().__init__(parent)
        self._compact = compact
        self._eval = evaluate({})
        self._sel: str | None = None
        self._hover: str | None = None
        self._rects: dict[str, QRectF] = {}
        self._paths: dict[str, QPainterPath] = {}
        self._anchors: dict[str, tuple[QPointF, str, float]] = {}
        self._zone = QRectF()
        self._geom: tuple | None = None
        self._horizontal = True
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(420, 292)
        pol = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        pol.setHeightForWidth(compact)
        self.setSizePolicy(pol)
        self.setAccessibleName("Site topology map")

    # -- data
    def set_view(self, view: dict | None) -> None:
        ev = evaluate(view)
        if ev != self._eval:
            self._eval = ev
            self.update()

    def evaluation(self) -> dict:
        return self._eval

    def selection(self) -> str | None:
        return self._sel

    def select(self, item: str | None, emit: bool = True) -> None:
        if item is not None and item not in NODE and item not in EDGE:
            return
        if item != self._sel:
            self._sel = item
            self.update()
        if emit and item:
            self.selected.emit(item)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(700, 300) if self._compact else QSize(760, 520)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return self._compact

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        """Compact maps ask for a short strip when wide and a taller block when narrow."""
        return 300 if width >= self.FLOW_WIDTH else 440

    # -- geometry
    FLOW_WIDTH = 560  # compact canvases at least this wide flow left to right

    def horizontal(self) -> bool:
        if self._compact:
            return self.width() >= self.FLOW_WIDTH
        return self.width() >= 1.5 * max(1, self.height())

    def scale(self) -> float:
        if self.horizontal():
            return max(0.9, min(1.7, min(self.width() / 700.0, self.height() / 330.0)))
        return max(0.8, min(1.7, min(self.width() / 760.0, self.height() / 520.0)))

    def _layout(self) -> None:
        geom = (self.width(), self.height())
        if geom == self._geom:
            return
        self._geom = geom
        s = self.scale()
        self._horizontal = hz = self.horizontal()
        top, bottom, side = (30 * s, 24 * s, 8 * s) if hz else (38 * s, 30 * s, 10 * s)
        ux, uy = side, top
        uw = max(1.0, self.width() - 2 * side)
        uh = max(1.0, self.height() - top - bottom)
        if hz:
            w = max(80.0, min(168 * s, uw / 5 - 30 * s))
            h = max(44.0, min(62 * s, (uh - 3 * 6 * s) / 4))
        else:
            w = max(90.0, min(184 * s, uw / 4 - 14 * s))
            h = max(48.0, min(72 * s, (uh - 4 * 16 * s) / 5))
        self._rects = {}
        for n in NODES:
            fx, fy = (n.hx, n.hy) if hz else (n.x, n.y)
            if hz:
                cx = ux + w / 2 + fx * (uw - w)
            else:
                cx = ux + fx * uw
            cy = uy + h / 2 + fy * (uh - h)
            self._rects[n.id] = QRectF(cx - w / 2, cy - h / 2, w, h)

        def along(r: QRectF) -> float:  # coordinate used to order ports on a node side
            return r.center().y() if hz else r.center().x()

        outs: dict[str, list[str]] = {}
        ins: dict[str, list[str]] = {}
        for e in EDGES:
            outs.setdefault(e.a, []).append(e.id)
            ins.setdefault(e.b, []).append(e.id)
        for ids in outs.values():
            ids.sort(key=lambda eid: along(self._rects[EDGE[eid].b]))
        for ids in ins.values():
            ids.sort(key=lambda eid: along(self._rects[EDGE[eid].a]))

        def port(nid: str, eid: str, out: bool) -> QPointF:
            r = self._rects[nid]
            ids = (outs if out else ins)[nid]
            n = len(ids)
            k = 0.0 if n == 1 else ids.index(eid) / (n - 1) - 0.5
            if hz:
                spread = min(r.height() * 0.45, 16 * s * (n - 1))
                return QPointF(r.right() if out else r.left(), r.center().y() + spread * k)
            spread = min(r.width() * 0.5, 22 * s * (n - 1))
            return QPointF(r.center().x() + spread * k, r.bottom() if out else r.top())

        self._paths, self._anchors = {}, {}
        for e in EDGES:
            p0, p1 = port(e.a, e.id, True), port(e.b, e.id, False)
            path = QPainterPath(p0)
            if hz:
                gap = p1.x() - p0.x()
                if abs(p0.y() - p1.y()) < 1:
                    path.lineTo(p1)
                    self._anchors[e.id] = (QPointF((p0.x() + p1.x()) / 2, p0.y()), "on", gap + 10 * s)
                else:
                    mx = p0.x() + gap / 2
                    rad = max(0.0, min(8 * s, gap / 2 - 1, abs(p1.y() - p0.y()) / 2))
                    dy = 1 if p1.y() > p0.y() else -1
                    path.lineTo(mx - rad, p0.y())
                    path.quadTo(QPointF(mx, p0.y()), QPointF(mx, p0.y() + dy * rad))
                    path.lineTo(mx, p1.y() - dy * rad)
                    path.quadTo(QPointF(mx, p1.y()), QPointF(mx + rad, p1.y()))
                    path.lineTo(p1)
                    self._anchors[e.id] = (QPointF(mx, (p0.y() + p1.y()) / 2), "on", gap + 10 * s)
            else:
                if abs(p0.x() - p1.x()) < 1:
                    path.lineTo(p1)
                    self._anchors[e.id] = (QPointF(p0.x(), (p0.y() + p1.y()) / 2), "side", 1e9)
                else:
                    my = p0.y() + (p1.y() - p0.y()) * 0.5
                    rad = max(0.0, min(10 * s, abs(p1.x() - p0.x()) / 2, (p1.y() - p0.y()) / 4))
                    dx = 1 if p1.x() > p0.x() else -1
                    path.lineTo(p0.x(), my - rad)
                    path.quadTo(QPointF(p0.x(), my), QPointF(p0.x() + dx * rad, my))
                    path.lineTo(p1.x() - dx * rad, my)
                    path.quadTo(QPointF(p1.x(), my), QPointF(p1.x(), my + rad))
                    path.lineTo(p1)
                    self._anchors[e.id] = (QPointF((p0.x() + p1.x()) / 2, my), "on",
                                           abs(p1.x() - p0.x()) - 2 * rad - 8 * s)
            self._paths[e.id] = path
        site = [self._rects[n.id] for n in NODES if n.zone == "site"]
        z = site[0]
        for r in site[1:]:
            z = z.united(r)
        if hz:
            pad = max(6.0, (self._rects["ont"].left() - self._rects["internet"].right()) / 2 - 2)
            self._zone = z.adjusted(-pad, -7 * s, pad, 7 * s)
        else:
            self._zone = z.adjusted(-8 * s, -26 * s, 8 * s, 10 * s)

    def node_rect(self, nid: str) -> QRectF:
        self._layout()
        return QRectF(self._rects[nid])

    def item_at(self, pos: QPointF) -> str | None:
        self._layout()
        for nid, r in self._rects.items():
            if r.adjusted(-2, -2, 2, 2).contains(pos):
                return nid
        stroker = QPainterPathStroker()
        stroker.setWidth(12)
        for eid, path in self._paths.items():
            if stroker.createStroke(path).contains(pos):
                return eid
        return None

    # -- events
    def resizeEvent(self, e) -> None:  # noqa: N802
        self._geom = None
        super().resizeEvent(e)

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        hit = self.item_at(e.position())
        if hit != self._hover:
            self._hover = hit
            self.setCursor(Qt.CursorShape.PointingHandCursor if hit else Qt.CursorShape.ArrowCursor)
            self.setToolTip(self._tooltip(hit) if hit else "")
            self.update()

    def leaveEvent(self, e) -> None:  # noqa: N802
        self._hover = None
        self.update()

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            hit = self.item_at(e.position())
            self.select(hit, emit=False)
            self.selected.emit(hit or "")

    def mouseDoubleClickEvent(self, e) -> None:  # noqa: N802
        hit = self.item_at(e.position())
        if hit in NODE:
            self.activated.emit(hit)

    def keyPressEvent(self, e) -> None:  # noqa: N802
        self._layout()
        if self._horizontal:
            order = [n.id for n in sorted(NODES, key=lambda n: (n.hx, n.hy))]
        else:
            order = [n.id for n in sorted(NODES, key=lambda n: (n.y, n.x))]
        k = e.key()
        if k in (Qt.Key.Key_Right, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Up):
            cur = self._sel if self._sel in order else None
            if cur is None:
                self.select(order[0])
            else:
                step = 1 if k in (Qt.Key.Key_Right, Qt.Key.Key_Down) else -1
                self.select(order[(order.index(cur) + step) % len(order)])
            e.accept()
            return
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) and self._sel:
            if self._sel in NODE:
                self.activated.emit(self._sel)
            else:
                self.selected.emit(self._sel)
            e.accept()
            return
        if k == Qt.Key.Key_Escape and self._sel:
            self.select(None, emit=False)
            self.selected.emit("")
            e.accept()
            return
        super().keyPressEvent(e)

    def focusInEvent(self, e) -> None:  # noqa: N802
        self.update()
        super().focusInEvent(e)

    def focusOutEvent(self, e) -> None:  # noqa: N802
        self.update()
        super().focusOutEvent(e)

    def _tooltip(self, item: str) -> str:
        lang = self._eval.get("lang", "en")
        if item in NODE:
            n = NODE[item]
            st = self._eval["nodes"][item]
            return f"{tr(lang, n.title)} · {tr(lang, n.subtitle)}\n{st['status']}"
        e = EDGE[item]
        st = self._eval["edges"][item]
        name = e.label or tr(lang, e.medium)
        return (f"{tr(lang, NODE[e.a].title)} → {tr(lang, NODE[e.b].title)}{' · ' + name if name else ''}"
                f"\n{st['reason']}")

    # -- painting
    @staticmethod
    def edge_color(e: Edge, state: str) -> QColor:
        if state == "failing":
            return QColor(C.BAD)
        if state == "planned":
            return QColor(C.LINE3)
        if e.path == "device":
            return QColor(C.OK)
        return QColor(PATH_COLOR.get(e.path, C.INK2))

    def node_texts(self, nid: str) -> tuple[str, str]:
        """Title and second line as actually drawn (short forms when the full ones do not fit)."""
        self._layout()
        s = self.scale()
        n, st, r = NODE[nid], self._eval["nodes"][nid], self._rects[nid]
        tfm = QFontMetricsF(self._title_font(s))
        sfm = QFontMetricsF(self._sub_font(s))
        lang = self._eval.get("lang", "en")
        tw = r.width() - 12 * s
        full_title, short_title = tr(lang, n.title), tr(lang, n.short)
        title = full_title if tfm.horizontalAdvance(full_title) <= tw else short_title
        if st["tone"] == "idle":
            full, short = tr(lang, n.subtitle), tr(lang, n.sub_short)
        else:
            full, short = st["status"], st["short"]
        sw = r.width() - 14 * s - 10 * s
        return title, (full if sfm.horizontalAdvance(full) <= sw else short)

    def _title_font(self, s: float) -> QFont:
        return font(max(11, round(12.5 * s)), QFont.Weight.DemiBold)

    def _sub_font(self, s: float) -> QFont:
        return font(max(10, round(11 * s)))

    def paintEvent(self, _e) -> None:  # noqa: N802
        self._layout()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        s = self.scale()
        ev = self._eval
        self._paint_zone(p, s)
        self._paint_edges(p, s, ev)
        self._paint_nodes(p, s, ev)
        self._paint_edge_labels(p, s, ev)
        self._paint_legend(p, s)
        self._paint_note(p, s, ev)

    def _paint_zone(self, p: QPainter, s: float) -> None:
        z = self._zone
        p.setPen(QPen(QColor(C.LINE2), 1, Qt.PenStyle.DashLine))
        p.setBrush(alpha(C.BG1, 0.6))
        p.drawRoundedRect(z, 10 * s, 10 * s)
        cf = caps_font(max(9, round(10 * s)))
        p.setFont(cf)
        p.setPen(QColor(C.INK3))
        if self._horizontal:
            width = max(10.0, self._rects["ap"].left() - z.left() - 22 * s)
        else:
            width = max(10.0, self._rects["ont"].left() - z.left() - 20 * s)
        fm = QFontMetricsF(cf)
        lang = self._eval.get("lang", "en")
        text = tr(lang, "Vera Italia · planned cabling")
        if fm.horizontalAdvance(text.upper()) > width:
            text = tr(lang, "Planned cabling")
        p.drawText(QRectF(z.left() + 12 * s, z.top() + 5 * s, width, 16 * s), Qt.AlignmentFlag.AlignVCenter,
                   fm.elidedText(text, Qt.TextElideMode.ElideRight, width))

    def _paint_edges(self, p: QPainter, s: float, ev: dict) -> None:
        for e in EDGES:
            st = ev["edges"][e.id]["state"]
            col = self.edge_color(e, st)
            hl = self._sel == e.id or self._hover == e.id
            if hl or self._sel in (e.a, e.b):
                col = mix(col, C.INK, 0.3)
            width = (2.6 if hl else 2.0 if st != "planned" else 1.4) * s
            pen = QPen(col, width)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            if e.wireless:
                pen.setDashPattern([0.05, 2.6 if st == "verified" else 3.4])
                pen.setWidthF(width * (1.35 if st == "verified" else 1.2))
            elif st != "verified":
                pen.setCapStyle(Qt.PenCapStyle.FlatCap)
                pen.setDashPattern([4.0, 3.0])
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            path = self._paths[e.id]
            p.drawPath(path)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            for pt in (path.pointAtPercent(0), path.pointAtPercent(1)):
                p.drawEllipse(pt, 2.4 * s, 2.4 * s)

    def edge_label(self, eid: str) -> str:
        """Label as drawn: the full one when it fits its segment, else the short one."""
        self._layout()
        e = EDGE[eid]
        if not e.label:
            return ""
        s = self.scale()
        fm = QFontMetricsF(font(max(9, round(10.5 * s)), QFont.Weight.DemiBold))
        _, _, avail = self._anchors[eid]
        return e.label if fm.horizontalAdvance(e.label) + 14 * s <= avail else e.short

    def _paint_edge_labels(self, p: QPainter, s: float, ev: dict) -> None:
        lf = font(max(9, round(10.5 * s)), QFont.Weight.DemiBold)
        fm = QFontMetricsF(lf)
        p.setFont(lf)
        for e in EDGES:
            text = self.edge_label(e.id)
            if not text:
                continue
            st = ev["edges"][e.id]["state"]
            pt, mode, _ = self._anchors[e.id]
            tw = fm.horizontalAdvance(text) + 12 * s
            r = QRectF(0, 0, tw, 17 * s)
            r.moveCenter(pt if mode == "on" else QPointF(pt.x() + 10 * s + tw / 2, pt.y()))
            p.setPen(QPen(QColor(C.LINE2), 1))
            p.setBrush(QColor(C.BG2))
            p.drawRoundedRect(r, 8.5 * s, 8.5 * s)
            col = self.edge_color(e, st) if st != "planned" else QColor(C.INK2)
            p.setPen(mix(col, C.INK, 0.2) if st != "planned" else col)
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)

    def _paint_nodes(self, p: QPainter, s: float, ev: dict) -> None:
        tf, sf = self._title_font(s), self._sub_font(s)
        tfm, sfm = QFontMetricsF(tf), QFontMetricsF(sf)
        for n in NODES:
            r = self._rects[n.id]
            st = ev["nodes"][n.id]
            sel, hov = self._sel == n.id, self._hover == n.id
            if sel and self.hasFocus():
                p.setPen(QPen(QColor(C.ETH), 1.5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(r.adjusted(-4 * s, -4 * s, 4 * s, 4 * s), 12 * s, 12 * s)
            p.setPen(QPen(QColor(C.INK if sel else C.LINE3 if hov else C.LINE2), 1.6 if sel else 1.0))
            p.setBrush(QColor(C.BG4 if (sel or hov) else C.BG3))
            p.drawRoundedRect(r, 9 * s, 9 * s)
            text_h = tfm.height() + sfm.height()
            ts = max(14.0, min(26 * s, r.height() - text_h - 9 * s))
            block = ts + 2 * s + text_h
            y0 = r.top() + (r.height() - block) / 2
            tile = QRectF(r.center().x() - ts / 2, y0, ts, ts)
            col = tone_color(st["tone"])
            accent = C.NET if n.id == "internet" else (C.INK if st["tone"] != "idle" else C.INK2)
            icons.paint(p, n.icon, tile, accent, 1.5)
            title, sub = self.node_texts(n.id)
            tx = QRectF(r.left() + 6 * s, tile.bottom() + 2 * s, r.width() - 12 * s, tfm.height())
            p.setFont(tf)
            p.setPen(QColor(C.INK))
            p.drawText(tx, Qt.AlignmentFlag.AlignCenter,
                       tfm.elidedText(title, Qt.TextElideMode.ElideRight, tx.width()))
            dot_w = 10 * s
            sw = min(sfm.horizontalAdvance(sub), r.width() - 14 * s - dot_w)
            sx = r.center().x() - (sw + dot_w) / 2
            sy = tx.bottom() - 1 * s
            if st["tone"] == "idle":
                p.setPen(QPen(QColor(C.INK3), 1.1))
                p.setBrush(Qt.BrushStyle.NoBrush)
            else:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(col)
            p.drawEllipse(QPointF(sx + 3 * s, sy + sfm.height() / 2), 2.8 * s, 2.8 * s)
            p.setFont(sf)
            p.setPen(mix(col, C.INK, 0.3) if st["tone"] != "idle" else QColor(C.INK3))
            p.drawText(QRectF(sx + dot_w, sy, sw + 2, sfm.height()), Qt.AlignmentFlag.AlignVCenter,
                       sfm.elidedText(sub, Qt.TextElideMode.ElideRight, sw + 1))

    def _paint_legend(self, p: QPainter, s: float) -> None:
        lg = font(max(9, round(10.5 * s)))
        fm = QFontMetricsF(lg)
        p.setFont(lg)
        x, y = 10 * s, self.height() - 11 * s
        items = [("solid", C.INK2, "Verified traffic"), ("dash", C.LINE3, "Planned, not verified"),
                 ("solid", C.BAD, "Verified failing"), ("dot", C.ETH, "Ethernet"), ("dot", C.WIFI, "Wi-Fi"),
                 ("dot", C.NET, "Internet")]
        lang = self._eval.get("lang", "en")
        for kind, col, text in items:
            text = tr(lang, text)
            need = (12 if kind == "dot" else 26) * s + fm.horizontalAdvance(text) + 14 * s
            if x + need > self.width() - 8:
                break
            if kind == "dot":
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(col))
                p.drawEllipse(QPointF(x + 4 * s, y), 3.2 * s, 3.2 * s)
                x += 12 * s
            else:
                pen = QPen(QColor(col), 1.8 * s)
                if kind == "dash":
                    pen.setDashPattern([4.0, 3.0])
                p.setPen(pen)
                p.drawLine(QPointF(x, y), QPointF(x + 20 * s, y))
                x += 26 * s
            p.setPen(QColor(C.INK3))
            p.drawText(QPointF(x, y + fm.ascent() / 2 - 1.5 * s), text)
            x += fm.horizontalAdvance(text) + 14 * s

    def _paint_note(self, p: QPainter, s: float, ev: dict) -> None:
        note = ev["site_note"]
        col = tone_color({"on": "ok", "off": "warn"}.get(ev["site"], "idle"))
        nf = font(max(10, round(11 * s)), QFont.Weight.DemiBold)
        fm = QFontMetricsF(nf)
        if self._horizontal:
            avail = self.width() - 20 * s
        else:
            avail = max(60.0, self._rects["internet"].left() - 22 * s)
        lines = [note]
        if fm.horizontalAdvance(note) + 30 * s > avail:
            head, _, tail = note.partition(" · ")
            lines = [head, tail] if tail and not self._horizontal else [head]
        nh = len(lines) * fm.height() + 6 * s
        nw = min(avail, max(fm.horizontalAdvance(t) for t in lines) + 28 * s)
        nr = QRectF(10 * s, 3 * s, nw, nh)
        p.setPen(QPen(alpha(col, 0.4), 1))
        p.setBrush(alpha(col, 0.12))
        p.drawRoundedRect(nr, 8 * s, 8 * s)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawEllipse(QPointF(nr.left() + 11 * s, nr.top() + 3 * s + fm.height() / 2), 3 * s, 3 * s)
        p.setFont(nf)
        for i, t in enumerate(lines):
            p.setPen(mix(col, C.INK, 0.4) if i == 0 else QColor(C.INK2))
            p.drawText(QRectF(nr.left() + 20 * s, nr.top() + 3 * s + i * fm.height(), nw - 26 * s, fm.height()),
                       Qt.AlignmentFlag.AlignVCenter, fm.elidedText(t, Qt.TextElideMode.ElideRight, nw - 26 * s))


PAGE_NAMES = {"reliability": "Reliability", "router": "Router", "devices": "Devices", "switch": "Switch",
              "wifi": "Wi-Fi", "ethernet": "Ethernet", "health": "Health"}


def edge_state_text(lang: str, state: str) -> str:
    return tr(lang, {"verified": "Traffic verified", "failing": "Verified failing"}.get(
        state, "Planned · not verified"))


# ---------------------------------------------------------------- inspector

class Inspector(QFrame):
    """Details for the selected node or link. Shows only data present in the view."""

    def __init__(self, action: Action, parent: QWidget | None = None):
        super().__init__(parent)
        self._action = action
        self._item: str | None = None
        self._sig = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(10)
        self._icon = _IconTile(36)
        head.addWidget(self._icon)
        tcol = QVBoxLayout()
        tcol.setSpacing(1)
        self._title = ElidedLabel("Select a device or link")
        self._title.setFont(font(15, QFont.Weight.DemiBold))
        self._sub = ElidedLabel("")
        self._sub.setStyleSheet(f"color: {C.INK3};")
        tcol.addWidget(self._title)
        tcol.addWidget(self._sub)
        head.addLayout(tcol, 1)
        lay.addLayout(head)
        self._pill = Pill("")
        lay.addWidget(self._pill, 0, Qt.AlignmentFlag.AlignLeft)
        self._grid_host = QWidget()
        self._grid = QGridLayout(self._grid_host)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(12)
        self._grid.setVerticalSpacing(6)
        self._grid.setColumnStretch(1, 1)
        lay.addWidget(self._grid_host)
        self._notes = QLabel()
        self._notes.setWordWrap(True)
        self._notes.setTextFormat(Qt.TextFormat.PlainText)
        self._notes.setStyleSheet(f"color: {C.INK2};")
        lay.addWidget(self._notes)
        self._open = QPushButton("Open")
        self._lang = "en"
        self._open.setIcon(icons.icon("arrow-right"))
        self._open.setCursor(Qt.CursorShape.PointingHandCursor)
        self._open.clicked.connect(self.open_related)
        lay.addWidget(self._open, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addStretch(1)
        self.show_item(None, evaluate({}), {})

    def item(self) -> str | None:
        return self._item

    def open_related(self) -> None:
        if self._item in NODE:
            self._action("navigate", {"page": NODE[self._item].page})
        elif self._item in EDGE:
            path = EDGE[self._item].path
            self._action("navigate", {"page": {"Ethernet": "ethernet", "Wi-Fi": "wifi"}.get(path, "devices")})

    def _rows(self, rows: list[tuple[str, str]]) -> None:
        while self._grid.count():
            w = self._grid.takeAt(0).widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        for i, (k, v) in enumerate(rows):
            kl = ElidedLabel(k)
            kl.setStyleSheet(f"color: {C.INK3}; font-size: 12px;")
            kl.setMaximumWidth(120)
            kl.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            vl = ElidedLabel(v)
            if any(ch.isdigit() for ch in v) and "." in v and " " not in v.strip():
                vl.setFont(font(13, mono=True))
            self._grid.addWidget(kl, i, 0, Qt.AlignmentFlag.AlignTop)
            self._grid.addWidget(vl, i, 1)
        self._grid_host.setVisible(bool(rows))

    def show_item(self, item: str | None, ev: dict, view: dict) -> None:
        item = item or None
        lang = self._lang = ev.get("lang", "en")

        def t(text: str, **fmt) -> str:
            return tr(lang, text, **fmt)

        sig = (item, repr(ev.get("nodes", {}).get(item) if item in NODE else ev.get("edges", {}).get(item)),
               ev.get("site"), tuple(sorted(ev.get("confirmed_links") or ())), lang)
        if self._sig == sig:
            return
        self._sig = sig
        self._item = item
        links = ev.get("confirmed_links") or set()
        planned = t("Planned · not physically confirmed")
        if item in EDGE:
            layout_text = t("Cabling confirmed on site") if item in links else planned
        elif item in NODE:
            own = {e.id for e in EDGES if item in (e.a, e.b)}
            layout_text = t("Cabling confirmed on site") if own and own <= links else planned
        else:
            layout_text = (t("{n} of {m} links confirmed on site", n=len(links), m=len(EDGES)) if links
                           else planned)
        if not item:
            self._icon.set("topology", C.INK3)
            self._title.setText(t("Select a device or link"))
            self._sub.setText(t("Click the map, or focus it and use the arrow keys."))
            self._pill.set("")
            self._pill.hide()
            self._rows([(t("Layout"), layout_text),
                        (t("Site"), {"on": t("On site"), "off": status_tr(lang, "Outside site")}
                         .get(ev.get("site"), t("Not confirmed")))])
            self._notes.setText(ev.get("site_detail", ""))
            self._notes.setVisible(True)
            self._open.hide()
            return
        self._pill.show()
        if item in NODE:
            n = NODE[item]
            st = ev["nodes"][item]
            self._icon.set(n.icon, C.NET if item == "internet" else C.INK)
            self._title.setText(t(n.title))
            self._sub.setText(t(n.subtitle))
            self._pill.set(st["status"], st["tone"])
            rows = list(st["facts"])
            for d in st["devices"][:6]:
                name = str(d.get("name") or t("Device"))
                bits = [str(d.get("address") or "").strip(), str(d.get("connection") or "").strip(),
                        status_tr(lang, d.get("status"))]
                rows.append((name, " · ".join(x for x in bits if x) or t("configured")))
            rows.append((t("Layout"), layout_text))
            self._rows(rows)
            self._notes.setText("\n".join(st["evidence"]))
            self._notes.setVisible(bool(st["evidence"]))
            self._open.setText(t("Open {page}", page=t(PAGE_NAMES.get(n.page, n.page.capitalize()))))
            self._open.setVisible(True)
        else:
            e = EDGE[item]
            st = ev["edges"][item]
            self._icon.set("wifi" if e.wireless else "ethernet",
                           PATH_COLOR.get(e.path, C.INK) if st["state"] != "planned" else C.INK3)
            self._title.setText(f"{t(NODE[e.a].title)} → {t(NODE[e.b].title)}")
            self._sub.setText(e.label or t(e.medium))
            self._pill.set(edge_state_text(lang, st["state"]),
                           {"verified": "ok", "failing": "bad"}.get(st["state"], "idle"))
            self._rows([(t("Medium"), t(e.medium) if e.medium else "—"),
                        (t("Carries"), e.path if e.path != "device" else t("Device traffic")),
                        (t("Link id"), e.id), (t("Layout"), layout_text)])
            self._notes.setText(st["reason"])
            self._notes.setVisible(True)
            self._open.setText(t("Open {page}", page=t({"Ethernet": "Ethernet", "Wi-Fi": "Wi-Fi"}
                                                      .get(e.path, "Devices"))))
            self._open.setVisible(e.path != "Internet")


class _IconTile(QWidget):
    def __init__(self, size: int = 36):
        super().__init__()
        self.setFixedSize(size, size)
        self._name, self._color = "topology", C.INK3

    def set(self, name: str, color: str) -> None:
        if (name, color) != (self._name, self._color):
            self._name, self._color = name, color
            self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(QColor(C.LINE), 1))
        p.setBrush(QColor(C.BG1))
        p.drawRoundedRect(r, 8, 8)
        icons.paint(p, self._name, r.adjusted(7, 7, -7, -7), self._color, 1.5)


# ---------------------------------------------------------------- page

class TopologyPage(QWidget):
    """Full-page interactive topology with an inspector."""

    SUMMARY = ("Internet → Huawei HG8247U → LAN1: existing switch, access points, receipt printers · "
               "LAN2: 25 m CAT6 → TL-SG105E → POS and the Surface Ethernet dock")

    def __init__(self, action: Action, parent: QWidget | None = None):
        super().__init__(parent)
        self._action = action
        self._view: dict = {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)
        body = QWidget()
        body.setObjectName("topobody")
        body.setStyleSheet(f"#topobody {{ background: {C.BG1}; }}")
        self.scroll.setWidget(body)
        root = QVBoxLayout(body)
        root.setContentsMargins(20, 14, 20, 16)
        root.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(10)
        self._layout_pill = Pill("Planned layout", "idle")
        head.addWidget(self._layout_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        self._sub = ElidedLabel(self.SUMMARY)
        self._sub.setStyleSheet(f"color: {C.INK2};")
        head.addWidget(self._sub, 1)
        self._updated = label("", "faint")
        head.addWidget(self._updated)
        root.addLayout(head)

        row = QHBoxLayout()
        row.setSpacing(14)
        self.canvas_card = Card(padding=10)
        self.canvas = TopologyCanvas()
        self.canvas_card.body.addWidget(self.canvas)
        row.addWidget(self.canvas_card, 1)
        insp_card = self._insp_card = Card("Inspector", padding=16)
        insp_card.setFixedWidth(300)
        self.inspector = Inspector(action)
        insp_card.body.addWidget(self.inspector, 1)
        row.addWidget(insp_card)
        root.addLayout(row, 1)
        self.canvas.selected.connect(self._on_select)
        self.canvas.activated.connect(self._on_activate)

    def _on_select(self, item: str) -> None:
        self.inspector.show_item(item or None, self.canvas.evaluation(), self._view)

    def _on_activate(self, item: str) -> None:
        if item in NODE:
            self._action("navigate", {"page": NODE[item].page})

    def refresh(self, view: dict) -> None:
        self._view = view if isinstance(view, dict) else {}
        self.canvas.set_view(self._view)
        ev = self.canvas.evaluation()
        lang = ev.get("lang", "en")
        self._layout_pill.set(*layout_pill(ev))
        self._sub.setText(tr(lang, self.SUMMARY))
        self._insp_card.title_label.setText(tr(lang, "Inspector"))
        self.canvas.setAccessibleName(tr(lang, "Site topology map"))
        now = self._view.get("now_ms")
        self._updated.setText(tr(lang, "Updated {time} Sarajevo", time=clock(now, True)) if now
                              else tr(lang, "Waiting for data"))
        self.inspector.show_item(self.canvas.selection(), ev, self._view)
