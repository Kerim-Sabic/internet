"""Report content: turns collected facts into a format-neutral document model.

Document = {"title", "subtitle", "meta": [(label, value)], "blocks": [...]} where blocks are
  {"t": "h1"|"h2"|"p"|"lead"|"small", "text": str}
  {"t": "kpis", "items": [{"label", "rows": [(name, value, tone)], "foot"}]}
  {"t": "table", "head": [...], "rows": [[...]], "widths": [rel...], "align": "lrc..."}
  {"t": "bullets", "items": [str]}
  {"t": "note", "text": str, "tone": "info"|"warn"}
  {"t": "chart", "chart": (w, h, prims)}
  {"t": "break"} / {"t": "keep", "blocks": [...]}
All strings are plain text; renderers escape them. Free text recorded by staff or the analysis
engine appears only in these private outputs, never in sanitized exports.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Any

from . import charts, collect
from .collect import DAY, HOUR, MINUTE, PATHS, Interruption, Scan
from .text import ZONE, Text

CONTENT_W = 493.0   # A4 width minus margins in points
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f​-‏ -‮⁦-⁩]")


def free(v: Any, n: int = 240) -> str:
    """Private free text: printable, single-line, bounded. Escaping is the renderer's job."""
    if v is None:
        return ""
    s = _CTRL.sub(" ", str(v))
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


class Ctx:
    def __init__(self, db, start_ms: int, end_ms: int, language: str, site: str,
                 record_id: str | None, trading: tuple[int, int], now_ms: int):
        self.db, self.start, self.end = db, start_ms, end_ms
        self.t = Text(language)
        self.site = free(site, 64) or "—"
        self.record_id = record_id
        self.trading = trading
        self.now = now_ms
        self.sc = collect.scan(db, start_ms, end_ms)
        self.incidents = collect.incidents(db, start_ms, end_ms)
        self.staff = collect.records(db, "staff", start_ms, end_ms)
        self.changes = collect.records(db, "change", start_ms, end_ms)
        self.switch = collect.records(db, "switch", start_ms, end_ms)
        self.router = collect.records(db, "router", start_ms, end_ms)
        self.outages, self.raw_stats = collect.interruptions(db, self.sc, self.router)
        if not self.router and not any(k == "router" for (_, k) in self.sc.kinds):
            self.sc.limits.append(("l.no_wan", {}))
        self._cache: dict[str, Any] = {}

    def all_outages(self) -> list[Interruption]:
        return [x for p in PATHS for x in self.outages[p]]

    def isp_intervals(self) -> tuple[list[Interruption], int]:
        keep, other = [], 0
        for it in sorted(self.all_outages(), key=lambda x: x.start_ms):
            if it.evidence and collect.isp_candidate(it.evidence):
                keep.append(it)
            else:
                other += 1
        return keep, other

    def local_intervals(self) -> list[Interruption]:
        return [x for x in self.all_outages() if x.evidence and x.evidence.get("gateway_class") == "failed"]

    def lazy(self, key, fn):
        if key not in self._cache:
            self._cache[key] = fn()
        return self._cache[key]

    def detail(self) -> dict:
        """ONE bounded individual-check pass (whole period <= 6 h, else its last hour)."""
        return self.lazy("detail", lambda: collect.detail(self.db, self.sc))

    def percentiles(self):
        return self.detail()["percentiles"]

    def radio(self):
        return self.detail()["radio"]

    def counters(self):
        return self.detail()["counters"]

    def events(self):
        return self.lazy("events", lambda: collect.events(self.db, self.sc, self.detail()["events"]))

    def staff_windows(self):
        return self.lazy("staffw", lambda: collect.staff_windows(self.db, self.sc,
                                                                 [r["ts_ms"] for r in self.staff]))

    def compare(self, ts: int):
        """Equal before/after windows around a change (<= 24 h, never past now), cached."""
        def run():
            span = min(INTERVENTION_WINDOW, max(0, self.now - ts))
            if span < HOUR:
                return None
            return span, collect.scan(self.db, ts - span, ts), collect.scan(self.db, ts, ts + span)
        return self.lazy(("cmp", ts), run)

    def device_impact(self) -> dict[str, list[int]]:
        out: dict[str, list[int]] = {}
        for it in self.all_outages():
            for role, c in ((it.evidence or {}).get("devices") or {}).items():
                x = out.setdefault(role, [0, 0])
                x[0] += c["ok"]
                x[1] += c["failed"]
        return out


# ---------------------------------------------------------------------------------------
# shared pieces
# ---------------------------------------------------------------------------------------

def _doc(c: Ctx, kind: str, subtitle: str | None = None) -> dict:
    t = c.t
    return {
        "kind": kind, "lang": t.lang,
        "title": t(f"title.{kind}"),
        "subtitle": subtitle or t.span(c.start, c.end),
        "site": c.site,
        "meta": [(t("site"), c.site), (t("tz"), "Europe/Sarajevo"),
                 (t("generated"), t.dt(c.now, False))],
        "footer": t("private"),
        "blocks": [],
    }


def _down(c: Ctx, path: str) -> float | None:
    a = c.sc.internet(path)
    return a.down_ms if a.rows else None


def _tone_avail(v):
    if v is None:
        return "muted"
    return "ok" if v >= 99.9 else "warn" if v >= 99.0 else "crit"


def _tone_cov(v):
    if v is None:
        return "muted"
    return "ok" if v >= 98 else "warn" if v >= 80 else "crit"


def kpis(c: Ctx) -> dict:
    t, sc = c.t, c.sc
    av = {p: sc.internet(p).availability for p in PATHS}
    cov = {p: sc.coverage(p) if sc.internet(p).rows else 0.0 for p in PATHS}
    down = {p: _down(c, p) for p in PATHS}
    open_n = sum(1 for i in c.incidents if i.get("end_ms") is None)

    def nm(v, f):
        return t("not_measured") if v is None else f(v)

    return {"t": "kpis", "items": [
        {"label": t("kpi.availability"),
         "rows": [(t.path(p), nm(av[p], t.pct), _tone_avail(av[p])) for p in PATHS],
         "foot": t("kpi.of_measured")},
        {"label": t("kpi.coverage"),
         "rows": [(t.path(p), t.pct(cov[p]), _tone_cov(cov[p])) for p in PATHS],
         "foot": t("kpi.of_period")},
        {"label": t("kpi.downtime"),
         "rows": [(t.path(p), nm(down[p], t.dur), "crit" if down[p] else "ok" if down[p] == 0 else "muted")
                  for p in PATHS],
         "foot": f"{t.dur(sc.trading_down_ms(*c.trading))} {t('kpi.trading')}"},
        {"label": t("kpi.incidents"),
         "rows": [(t("kpi.incidents"), str(len(c.incidents)), "warn" if c.incidents else "ok"),
                  (t("kpi.open"), str(open_n), "crit" if open_n else "ok")],
         "foot": ""},
    ]}


def headline(c: Ctx) -> str:
    t, sc = c.t, c.sc
    if not sc.has_internet():
        return t("s.headline_nodata")
    d = {p: _down(c, p) for p in PATHS}
    if not any(d.values()):
        return t("s.headline_ok")
    return t("s.headline_down", eth=t.dur(d["Ethernet"]) if d["Ethernet"] is not None else t("not_measured"),
             wifi=t.dur(d["Wi-Fi"]) if d["Wi-Fi"] is not None else t("not_measured"))


def impact(c: Ctx) -> list[str]:
    t, sc = c.t, c.sc
    o, cl = c.trading
    out = []
    td = sc.trading_down_ms(o, cl)
    if sc.has_internet():
        out.append(t("s.impact_trading", dur=t.dur(td), open=o, close=cl) if td else
                   t("s.impact_none", open=o, close=cl))
    both = sc.both_down_ms()
    if both:
        out.append(t("s.impact_both_svc" if sc.service().rows else "s.impact_both", dur=t.dur(both)))
    for role, (ok, failed) in sorted(c.device_impact().items()):
        if failed:
            out.append(t("s.impact_devices", role=free(role, 40), failed=failed, total=ok + failed))
    if c.staff:
        out.append(t("s.impact_staff", n=len(c.staff)))
    seen = set()
    for inc in c.incidents:
        txt = free(inc.get("impact"), 200)
        if txt and txt not in seen and len(seen) < 3:
            seen.add(txt)
            out.append(txt)
    for p in PATHS:
        cov = sc.coverage(p) if sc.internet(p).rows else 0.0
        if cov is not None and cov < 95:
            out.append(f"{t.path(p)}: " + t("s.coverage_low", cov=t.pct(cov)))
    return out


def actions(c: Ctx) -> list[str]:
    t, sc = c.t, c.sc
    out = []
    unknown = max(sc.unknown_ms(p) for p in PATHS)
    if unknown > 0.01 * (c.end - c.start):
        out.append(t("a.coverage", dur=t.dur(unknown)))
    isp, _ = c.isp_intervals()
    if isp:
        out.append(t("a.isp", n=len(isp)))
    loc = c.local_intervals()
    if loc:
        out.append(t("a.local", n=len(loc)))
    de, dw = _down(c, "Ethernet") or 0, _down(c, "Wi-Fi") or 0
    if dw >= 5 * MINUTE and dw > 2 * de and sc.internet("Ethernet").rows:
        out.append(t("a.wifi", wifi=t.dur(dw), eth=t.dur(de)))
    seen = set()
    for inc in c.incidents:
        a = free(inc.get("action"), 200)
        if a and a not in seen and len(seen) < 4 and inc.get("end_ms") is None:
            seen.add(a)
            out.append(t("a.incident", text=a))
    return out or [t("a.none")]


def incident_table(c: Ctx, items: list[dict], limit: int = 40) -> dict:
    t = c.t
    rows = []
    for i in items[:limit]:
        end = i.get("end_ms")
        rows.append([t.dt(i["start_ms"], False), t.dt(end, False) if end else t("ongoing"),
                     t.dur((end or min(c.now, c.end)) - i["start_ms"]),
                     free(i.get("title"), 90) or "—", free(i.get("domain"), 24),
                     free(i.get("status"), 16), free(i.get("confidence"), 16),
                     ", ".join(t.short(p) for p in (i.get("paths") or []) if isinstance(p, str))])
    return {"t": "table", "head": [t("th.start"), t("th.end"), t("th.duration"), t("th.title"),
                                   t("th.domain"), t("th.status"), t("th.confidence"), t("th.paths")],
            "rows": rows, "widths": [1.3, 1.3, 0.8, 2.3, 0.75, 0.8, 0.95, 0.8], "align": "llllllll"}


def lim_text(t: Text, key: str, kw: dict) -> str:
    kw = dict(kw)
    if "dur_ms" in kw:
        kw["dur"] = t.dur(kw["dur_ms"])
    if "start_ms" in kw:
        kw["start"] = t.dt(kw["start_ms"], False)
    if "end_ms" in kw:
        kw["end"] = t.dt(kw["end_ms"], False)
    return t(key, **kw)


def limitations(c: Ctx) -> list[dict]:
    t = c.t
    items, seen = [], set()
    for key, kw in c.sc.limits:
        s = lim_text(t, key, kw)
        if s not in seen:
            seen.add(s)
            items.append(s)
    items.append(t("l.rollup"))
    if c.incidents:
        items.append(t("l.text"))
    return [{"t": "h2", "text": t("sec.limitations")}, {"t": "bullets", "items": items},
            {"t": "h2", "text": t("sec.method")}, {"t": "small", "text": t("s.method")},
            {"t": "small", "text": t("timezone")}]


def strip_block(c: Ctx, markers=None, start=None, end=None) -> dict:
    return {"t": "chart", "chart": charts.strip(c.t, c.sc, CONTENT_W, start, end, markers)}


def outage_rows(c: Ctx, items: list[Interruption], limit: int = 60) -> list[list[str]]:
    t = c.t
    rows = []
    for it in items[:limit]:
        ev = it.evidence or {}
        rows.append([t.short(it.path), t.dt(it.start_ms), t.dt(it.end_ms) if it.end_ms else "—",
                     t.dur(it.duration_ms), gw_text(t, ev), direct_text(t, ev), other_text(t, ev),
                     (t("s.precise") if it.precise else t("s.minute"))
                     + ("\n" + t("s.outside_short") if ev.get("site") == "outside" else "")])
    return rows


def outage_table(c: Ctx, items: list[Interruption]) -> dict:
    t = c.t
    return {"t": "table", "head": [t("path"), t("th.first_fail"), t("th.recovered"), t("th.duration"),
                                   t("th.gateway"), t("th.direct"), t("th.other_path"), t("th.timing")],
            "rows": outage_rows(c, items), "widths": [0.8, 1.45, 1.45, 0.85, 1.25, 1.1, 0.8, 0.7],
            "align": "llllllll", "note": t("s.timing_note")}


def gw_text(t: Text, ev: dict) -> str:
    if "gateway" in ev:
        g = ev["gateway"]
        n = g["ok"] + g["failed"]
        if not n:
            return t("not_measured")
        return t("s.gw_answered", ok=g["ok"], n=n) if g["ok"] >= g["failed"] else \
            t("s.gw_failed", failed=g["failed"], n=n)
    g = ev.get("gateway_minutes") or {}
    n = (g.get("ok") or 0) + (g.get("failed") or 0)
    if not n:
        return t("not_measured")
    return f"{t('s.gw_answered', ok=g['ok'], n=n)} min" if not g.get("failed") else \
        f"{t('s.gw_failed', failed=g['failed'], n=n)} min"


def direct_text(t: Text, ev: dict) -> str:
    d = ev.get("direct") or {}
    total = d.get("targets")
    if total is None:
        total = (d.get("failed_targets") or 0) + (d.get("ok_targets") or 0)
    if not total:
        return t("not_measured")
    return t("s.direct", failed=d.get("failed_targets") or 0, total=total)


def other_text(t: Text, ev: dict) -> str:
    return {"down": t("st.down"), "mixed": t("st.mixed"), "up": t("st.up"),
            "nodata": t("st.nodata")}.get(ev.get("other_path"), "—")


def wan_text(t: Text, ev: dict) -> str:
    w = ev.get("wan") or {}
    parts = []
    if w.get("los"):
        parts.append(t("s.los"))
    if isinstance(w.get("wan"), str):
        parts.append(free(w["wan"], 30))
    return ", ".join(parts) if parts else t("not_measured")


def comparison(c: Ctx) -> dict:
    t, sc = c.t, c.sc
    pct = c.percentiles()
    cnt = c.counters()

    def row(label, f):
        return [label] + [f(p) for p in PATHS]

    def a(p, k):
        return sc.acc(p, k)

    def nm(acc, v, fmt):
        return fmt(v) if acc.rows and v is not None else t("not_measured")

    rows = [
        row(t("m.availability"), lambda p: nm(a(p, "internet"), a(p, "internet").availability, t.pct)),
        row(t("m.coverage"), lambda p: t.pct(sc.coverage(p) if a(p, "internet").rows else 0.0)),
        row(t("m.downtime"), lambda p: nm(a(p, "internet"), a(p, "internet").down_ms, t.dur)),
        row(t("m.unknown"), lambda p: t.dur(sc.unknown_ms(p))),
        row(t("m.outside"), lambda p: t.dur(sc.outside_ms(p))),
        row(t("m.trading_down"), lambda p: t.dur(sc.trading_down_ms(*c.trading, path=p))
            if a(p, "internet").rows else t("not_measured")),
        row(t("m.gateway_ms"), lambda p: nm(a(p, "gateway"), a(p, "gateway").latency, t.ms)),
        row(t("m.gateway_loss"), lambda p: nm(a(p, "gateway"), a(p, "gateway").loss_pct, t.pct)),
        row(t("m.tcp_ms"), lambda p: nm(a(p, "tcp"), a(p, "tcp").latency, t.ms)),
        row(t("m.tcp_fail"), lambda p: nm(a(p, "tcp"), a(p, "tcp").fail_pct, t.pct)),
        row(t("m.dns_ms"), lambda p: nm(a(p, "dns"), a(p, "dns").latency, t.ms)),
        row(t("m.dns_fail"), lambda p: nm(a(p, "dns"), a(p, "dns").fail_pct, t.pct)),
        row(t("m.https_ms"), lambda p: nm(a(p, "https"), a(p, "https").latency, t.ms)),
        row(t("m.https_fail"), lambda p: nm(a(p, "https"), a(p, "https").fail_pct, t.pct)),
    ]
    for kind in ("gateway", "tcp"):
        if any((p, kind) in pct for p in PATHS):
            rows.append(row(f"{t.kind(kind)} p50 / p95",
                            lambda p, k=kind: (f"{t.ms(pct[(p, k)][50])} / {t.ms(pct[(p, k)][95])}"
                                               if (p, k) in pct else t("not_measured"))))
    rows.append(row(f"{t('m.link')} · {detail_label(c)}" if not c.detail()["full"] else t("m.link"), lambda p: (f"{t.num(cnt[p]['speed_mbps'], 0)} Mb/s"
                                       + (f" {cnt[p]['duplex']}" if cnt[p]["duplex"] else ""))
                    if p in cnt and cnt[p]["speed_mbps"] else t("not_measured")))
    errs = sc.aux.get("errors") or {}
    if errs:
        rows.append(row(t("m.errors_period"), lambda p: str(errs[p]) if p in errs else t("not_measured")))
    else:
        rows.append(row(f"{t('m.errors')} · {detail_label(c)}",
                        lambda p: str(sum(cnt[p]["increase"].values())) if p in cnt and cnt[p].get("counters")
                        else t("not_measured")))
    svc = sc.service()
    if svc.rows:
        rows.append([t("m.service"), t.pct(svc.availability), ""])
        rows.append([t("m.service_down"), t.dur(svc.down_ms), ""])
    else:
        rows.append([t("m.both"), t.dur(sc.both_down_ms()), ""])
    return {"t": "table", "head": [t("th.metric"), t.path("Ethernet"), t.path("Wi-Fi")],
            "rows": rows, "widths": [2.2, 1.4, 1.4], "align": "lrr"}


def checks_table(c: Ctx) -> dict:
    t, sc = c.t, c.sc
    pct = c.percentiles()
    rows = []
    order = ("internet", "gateway", "tcp", "dns", "system_dns", "https", "device", "link", "wifi",
             "counters", "health")
    for p in PATHS + ("System",):
        for k in order:
            a = sc.kinds.get((p, k))
            if not a or not a.rows:
                continue
            q = pct.get((p, k))
            rows.append([t.short(p), t.kind(k), t.num(a.n, 0), t.pct(a.success_pct), t.num(a.failed, 0),
                         t.num(a.missing, 0),
                         f"{t.ms(a.latency)} / {t.ms(a.lat_max)}" if a.latency is not None else "—",
                         f"{t.ms(q[50])} / {t.ms(q[95])}" if q else "—"])
    return {"t": "table", "head": [t("path"), t("th.kind"), t("th.checks"), t("th.success"),
                                   t("th.failed"), t("th.unknown"), t("th.latency"), t("th.p")],
            "rows": rows, "widths": [1.1, 1.4, 0.8, 0.85, 0.75, 0.75, 1.35, 1.2], "align": "llrrrrrr"}


def latency_chart(c: Ctx, start: int | None = None, end: int | None = None) -> dict:
    t, sc = c.t, c.sc
    start = start or c.start
    end = end or c.end
    hours = sorted({h for (h, _, _) in sc.hourly if start - HOUR < h < end})
    series = []
    for p in PATHS:
        for k, label in (("gateway", t.kind("gateway")), ("tcp", t.kind("tcp"))):
            pts = []
            prev = None
            for h in hours:
                if prev is not None and h - prev > HOUR:
                    pts.append((prev + HOUR, None))
                a = sc.hourly.get((h, p, k))
                pts.append((h + HOUR // 2, a.latency if a else None))
                prev = h
            if any(v is not None for _, v in pts):
                color = charts.PATH_COLOR[p] if k == "tcp" else ("#2F6FD1" if p == "Ethernet" else "#7457D9")
                series.append((f"{t.path(p).split(' ')[0]} · {label}", color, pts))
    if not series:
        return {"t": "keep", "blocks": [{"t": "h2", "text": t("sec.latency")},
                                        {"t": "small", "text": t("not_measured")}]}
    return {"t": "keep", "blocks": [{"t": "h2", "text": t("sec.latency")},
                                    {"t": "chart", "chart": charts.lines(t, series, start, end, CONTENT_W, "ms")}]}


def gaps_block(c: Ctx) -> list[dict]:
    t, sc = c.t, c.sc
    out = []
    rows = []
    total = 0
    count = 0
    for p in PATHS:
        for s, e in sc.gaps(p):
            total += e - s
            count += 1
            if len(rows) < 30:
                rows.append([t.short(p), t.dt(s, False), t.dt(e, False), t.dur(e - s)])
    if not count:
        out.append({"t": "p", "text": t("s.no_gaps")})
    else:
        out.append({"t": "p", "text": t("s.gaps_total", n=count, dur=t.dur(total))})
        out.append({"t": "table", "head": [t("path"), t("th.start"), t("th.end"), t("th.duration")],
                    "rows": rows, "widths": [1, 1.6, 1.6, 1], "align": "lllr"})
    h = [sc.acc(p, "health") for p in ("System",) + PATHS]
    ok = sum(a.ok for a in h)
    bad = sum(a.failed for a in h)
    if ok or bad:
        out.append({"t": "p", "text": t("s.health", ok=int(ok), bad=int(bad))})
    return out


def events_block(c: Ctx) -> list[dict]:
    t = c.t
    ev = c.events()
    if not ev:
        return [{"t": "p", "text": t("s.no_events")}]
    counts: dict[tuple, int] = {}
    for e in ev:
        k = (e["provider"], e["event_id"], e["category"])
        counts[k] = counts.get(k, 0) + 1
    rows = [[free(p, 60) or "—", str(i) if i is not None else "—", free(cat, 30) or "—", str(n)]
            for (p, i, cat), n in sorted(counts.items(), key=lambda kv: -kv[1])[:20]]
    out = [{"t": "table", "head": [t("th.provider"), t("th.event_id"), t("th.category"), t("th.count")],
            "rows": rows, "widths": [2.6, 0.8, 1.3, 0.6], "align": "lrlr"}]
    recent = [[t.dt(e["ts_ms"]), free(e["provider"], 60) or "—",
               str(e["event_id"]) if e["event_id"] is not None else "—", free(e["category"], 30) or "—"]
              for e in ev[-15:]]
    out.append({"t": "table", "head": [t("th.time"), t("th.provider"), t("th.event_id"), t("th.category")],
                "rows": recent, "widths": [1.5, 2.4, 0.8, 1.2], "align": "llrl"})
    return out


def equipment_block(c: Ctx) -> list[dict]:
    t = c.t
    rows = []
    for r in c.switch[-40:]:
        d = r["data"]
        ports = d.get("ports") if isinstance(d.get("ports"), list) else [d]
        for pd in ports[:48]:
            if not isinstance(pd, dict):
                continue
            port = pd.get("port")
            if not isinstance(port, int) or isinstance(port, bool):
                continue
            ed = pd.get("error_delta")
            rows.append([t.dt(r["ts_ms"], False), t("k.switch"), f"{t('th.port')} {port}",
                         free(pd.get("link"), 20) or "—",
                         str(ed) if isinstance(ed, int) and not isinstance(ed, bool) else "—"])
    for r in c.router[-40:]:
        d = r["data"]
        los = d.get("los")
        rows.append([t.dt(r["ts_ms"], False), t("k.router"), "WAN", free(d.get("wan"), 20) or "—",
                     (t("s.los") if los else t("no")) if isinstance(los, bool) else "—"])
    if not rows:
        return [{"t": "p", "text": t("s.no_equipment")}]
    rows.sort(key=lambda r: r[0])
    return [{"t": "table", "head": [t("th.time"), t("th.kind"), t("th.port"), t("th.link"), t("th.errors")],
             "rows": rows[-60:], "widths": [1.5, 1, 0.9, 1.4, 1.4], "align": "lllll"}]


def detail_label(c: Ctx) -> str:
    t = c.t
    d = c.detail()
    if d["full"]:
        return t("s.whole_period")
    return t("s.last_hour", start=t.dt(d["window"][0], False), end=t.clock(d["window"][1]))


def radio_block(c: Ctx) -> list[dict]:
    t = c.t
    r = c.radio()
    aux = c.sc.aux
    rows = []
    if aux.get("bssid_minutes") or aux.get("q_min") is not None:
        if aux.get("q_min") is not None:
            rows.append([f"{t('th.quality')} min / max · {t('s.whole_period')}",
                         f"{t.pct(aux['q_min'], 0)} / {t.pct(aux['q_max'], 0)}"])
        if aux.get("bssid_minutes"):
            rows.append([f"{t('th.roams')} · {t('s.whole_period')} ({t('s.minute')})", str(aux["bssid_changes"])])
    if r["samples"]:
        w = detail_label(c)
        rows += [[f"{t('th.samples')} · {w}", t.num(r["samples"], 0)],
                 [f"{t('th.signal')} · {w}", " / ".join(t.num(v, 0) if v is not None else "—"
                                                        for v in (r["rssi_min"], r["rssi_avg"], r["rssi_max"]))],
                 [f"{t('th.channel')} · {w}", ", ".join(map(str, r["channels"])) or "—"],
                 [f"{t('th.roams')} · {w}", str(r["roams"])]]
        if r["quality_avg"] is not None:
            rows.append([f"{t('th.quality')} avg · {w}", t.pct(r["quality_avg"], 0)])
        if r["rx_mbps_avg"] is not None:
            rows.append([f"Rx / Tx Mb/s avg · {w}", f"{t.num(r['rx_mbps_avg'], 0)} / {t.num(r['tx_mbps_avg'], 0)}"])
    if not rows:
        return [{"t": "p", "text": t("not_measured")}]
    return [{"t": "table", "head": [t("th.metric"), t("th.value")], "rows": rows,
             "widths": [2.6, 1.4], "align": "lr"}]


# ---------------------------------------------------------------------------------------
# reports
# ---------------------------------------------------------------------------------------

def management(c: Ctx) -> dict:
    t = c.t
    d = _doc(c, "management")
    b = d["blocks"]
    b.append({"t": "lead", "text": headline(c)})
    b.append(kpis(c))
    b.append({"t": "h2", "text": t("sec.timeline")})
    b.append(strip_block(c, markers=[r["ts_ms"] for r in c.staff]))
    b.append({"t": "keep", "blocks": [{"t": "h2", "text": t("sec.impact")},
                                       {"t": "bullets", "items": impact(c) or [t("none")]}]})
    b.append({"t": "keep", "blocks": [{"t": "h2", "text": t("sec.actions")},
                                       {"t": "bullets", "items": actions(c)}]})
    b.append({"t": "break"})
    b.append({"t": "h1", "text": t("sec.incidents")})
    b.append(incident_table(c, c.incidents) if c.incidents else {"t": "p", "text": t("s.no_incidents")})
    outs = sorted(c.all_outages(), key=lambda x: x.start_ms)
    if outs:
        b.append({"t": "h2", "text": t("sec.outages")})
        b.append(outage_table(c, outs))
    b.extend(limitations(c))
    return d


def technical(c: Ctx) -> dict:
    t = c.t
    d = _doc(c, "technical")
    b = d["blocks"]
    b.append({"t": "lead", "text": headline(c)})
    b.append({"t": "h2", "text": t("sec.comparison")})
    b.append(comparison(c))
    b.append({"t": "h2", "text": t("sec.timeline")})
    b.append(strip_block(c, markers=[r["ts_ms"] for r in c.staff]))
    b.append(latency_chart(c))
    b.append({"t": "h2", "text": t("sec.checks")})
    b.append(checks_table(c))
    outs = sorted(c.all_outages(), key=lambda x: x.start_ms)
    b.append({"t": "h2", "text": t("sec.outages")})
    b.append(outage_table(c, outs) if outs else {"t": "p", "text": t("s.headline_ok")})
    b.append({"t": "h2", "text": t("sec.wifi")})
    b.extend(radio_block(c))
    b.append({"t": "h2", "text": t("sec.switch")})
    b.extend(equipment_block(c))
    b.append({"t": "h2", "text": t("sec.events")})
    b.extend(events_block(c))
    b.append({"t": "h2", "text": t("sec.health")})
    b.extend(gaps_block(c))
    b.append({"t": "h2", "text": t("sec.incidents")})
    b.append(incident_table(c, c.incidents) if c.incidents else {"t": "p", "text": t("s.no_incidents")})
    b.extend(limitations(c))
    return d


def _local_floor(ms: int, unit: str) -> int:
    t = dt.datetime.fromtimestamp(ms / 1000, ZONE)
    t = t.replace(minute=0, second=0, microsecond=0)
    if unit == "day":
        t = dt.datetime.combine(t.date(), dt.time(), ZONE)
    return int(t.timestamp() * 1000)


def _next_day(ms: int) -> int:
    d = dt.datetime.fromtimestamp(ms / 1000, ZONE).date() + dt.timedelta(days=1)
    return int(dt.datetime.combine(d, dt.time(), ZONE).timestamp() * 1000)


def buckets(c: Ctx, unit: str) -> list[tuple[int, int]]:
    out = []
    cur = _local_floor(c.start, unit)
    while cur < c.end and len(out) < 5000:
        nxt = cur + HOUR if unit == "hour" else _next_day(cur)
        out.append((max(cur, c.start), min(nxt, c.end)))
        cur = nxt
    return out


def bucket_acc(c: Ctx, s: int, e: int, path: str, kind: str) -> collect.Acc:
    acc = collect.Acc()
    h = (s // HOUR) * HOUR
    while h < e:
        a = c.sc.hourly.get((h, path, kind))
        if a:
            acc.merge(a)
        h += HOUR
    return acc


def period_rows(c: Ctx, unit: str, limit: int) -> tuple[list, list, bool]:
    t, sc = c.t, c.sc
    rows, bars = [], []
    bk = buckets(c, unit)
    truncated = len(bk) > limit
    for s, e in bk:
        vals, cov, cells = {}, {}, []
        for p in PATHS:
            a = bucket_acc(c, s, e, p, "internet")
            g = bucket_acc(c, s, e, p, "gateway")
            cv = sc.coverage(p, s, e) if a.rows else 0.0
            cov[p] = cv
            vals[p] = a.down_ms / MINUTE if a.rows else None
            cells += [t.pct(a.availability) if a.rows else "—", t.pct(cv, 0),
                      t.dur(a.down_ms) if a.rows else "—", t.ms(g.latency)]
        label = t.clock(s) if unit == "hour" else f"{t.weekday(s)} {t.date(s)}"
        rows.append([label] + cells)
        bars.append((t.clock(s) if unit == "hour" else t.weekday(s), vals, cov))
    if truncated:
        rows = rows[:limit]
    return rows, bars, truncated


def _period_table(c: Ctx, rows, unit) -> dict:
    t = c.t
    eth, wifi = t.path("Ethernet").split(" ")[0], t.path("Wi-Fi").split(" ")[0]
    head = [t("th.hour") if unit == "hour" else t("th.day")]
    for p in (eth, wifi):
        head += [f"{p} {t('th.availability').lower()}", t("th.coverage"), t("th.downtime"), t("th.gateway")]
    return {"t": "table", "head": head, "rows": rows,
            "widths": [1.3] + [1.0, 0.75, 0.9, 0.8] * 2, "align": "lrrrrrrrr"}


def hourly(c: Ctx) -> dict:
    t = c.t
    d = _doc(c, "hourly")
    b = d["blocks"]
    b.append({"t": "lead", "text": headline(c)})
    b.append(kpis(c))
    b.append(strip_block(c, markers=[r["ts_ms"] for r in c.staff]))
    rows, bars, truncated = period_rows(c, "hour", 24 * 8)
    if len(bars) <= 24 * 8:
        b.append({"t": "h2", "text": t("th.downtime")})
        b.append({"t": "chart", "chart": charts.bars(t, bars, CONTENT_W)})
    b.append({"t": "h2", "text": t("sec.hourly")})
    b.append(_period_table(c, rows, "hour"))
    if truncated:
        c.sc.limits.append(("l.capped", {"what": "hourly table (8 days)"}))
    b.append(latency_chart(c))
    b.append({"t": "h2", "text": t("sec.incidents")})
    b.append(incident_table(c, c.incidents) if c.incidents else {"t": "p", "text": t("s.no_incidents")})
    b.extend(limitations(c))
    return d


def weekly(c: Ctx) -> dict:
    t = c.t
    d = _doc(c, "weekly")
    b = d["blocks"]
    b.append({"t": "lead", "text": headline(c)})
    b.append(kpis(c))
    b.append(strip_block(c, markers=[r["ts_ms"] for r in c.staff]))
    rows, bars, truncated = period_rows(c, "day", 62)
    b.append({"t": "h2", "text": t("sec.daily")})
    b.append({"t": "chart", "chart": charts.bars(t, bars[:62], CONTENT_W)})
    b.append(_period_table(c, rows, "day"))
    b.append({"t": "keep", "blocks": [{"t": "h2", "text": t("sec.heat")},
                                       {"t": "chart", "chart": charts.heat(t, heat_rows(c), CONTENT_W)}]})
    b.append({"t": "keep", "blocks": [{"t": "h2", "text": t("sec.actions")},
                                       {"t": "bullets", "items": actions(c)}]})
    b.append({"t": "h2", "text": t("sec.incidents")})
    b.append(incident_table(c, c.incidents) if c.incidents else {"t": "p", "text": t("s.no_incidents")})
    b.extend(limitations(c))
    return d


def heat_rows(c: Ctx) -> list[tuple[str, list[float | None]]]:
    t, sc = c.t, c.sc
    days = buckets(c, "day")
    by_date = len(days) <= 14
    grid: dict[Any, list] = {}
    labels: dict[Any, str] = {}
    for s, e in days:
        key = s if by_date else c.t.local(s).weekday()
        labels[key] = (f"{t.weekday(s)} {t.local(s).strftime('%d.%m.' if t.lang == 'bs' else '%m-%d')}"
                       if by_date else t.weekday(s))
        row = grid.setdefault(key, [None] * 24)
        h = (s // HOUR) * HOUR
        while h < e:
            lh = t.local(h).hour
            mins = None
            for p in PATHS:
                a = sc.hourly.get((h, p, "internet"))
                if a and a.rows:
                    mins = max(mins or 0.0, a.down_ms / MINUTE)
            if mins is not None:
                row[lh] = (row[lh] or 0.0) + mins
            h += HOUR
    keys = sorted(grid) if by_date else sorted(grid)
    return [(labels[k], grid[k]) for k in keys]


def incident(c: Ctx) -> dict:
    t = c.t
    items = c.incidents
    if c.record_id:
        items = [i for i in items if str(i.get("id")) == str(c.record_id)]
        if not items:   # may lie outside the requested range: look it up directly
            items = [i for i in collect.incidents(c.db, 0, 2 ** 62) if str(i.get("id")) == str(c.record_id)]
    d = _doc(c, "incident")
    b = d["blocks"]
    if not items:
        b.append({"t": "p", "text": t("s.incident_missing") if c.record_id else t("s.no_incidents")})
        b.extend(limitations(c))
        return d
    if len(items) > 1:
        b.append(incident_table(c, items))
    for n, inc in enumerate(items[:30]):
        s = inc["start_ms"]
        e = inc.get("end_ms") or min(c.now, c.end)
        if n:
            b.append({"t": "break"})
        b.append({"t": "h1", "text": free(inc.get("title"), 120) or t("title.incident")})
        meta = [[t("th.start"), t.dt(s)], [t("th.end"), t.dt(inc.get("end_ms")) if inc.get("end_ms") else t("ongoing")],
                [t("th.duration"), t.dur(e - s)], [t("th.domain"), free(inc.get("domain"), 40) or "—"],
                [t("th.status"), free(inc.get("status"), 30) or "—"],
                [t("th.confidence"), free(inc.get("confidence"), 30) or "—"],
                [t("th.paths"), ", ".join(t.path(p) for p in inc.get("paths") or [] if isinstance(p, str)) or "—"]]
        b.append({"t": "table", "head": [t("th.metric"), t("th.value")], "rows": meta,
                  "widths": [1.2, 3], "align": "ll"})
        lo, hi = max(c.start, s - 30 * MINUTE), min(c.end, e + 30 * MINUTE)
        if hi > lo:
            b.append({"t": "chart", "chart": charts.strip(t, c.sc, CONTENT_W, lo, hi,
                                                          [r["ts_ms"] for r in c.staff if lo <= r["ts_ms"] <= hi])})
        for key, field in (("sec.evidence", "evidence"), ("sec.missing", "missing")):
            vals = [free(x, 240) for x in (inc.get(field) or []) if isinstance(x, (str, int, float))][:20]
            if vals:
                b.append({"t": "h2", "text": t(key)})
                b.append({"t": "bullets", "items": vals})
        if inc.get("action"):
            b.append({"t": "h2", "text": t("sec.actions")})
            b.append({"t": "bullets", "items": [free(inc.get("action"), 300)]})
        rel = [x for x in c.all_outages() if x.start_ms < e and (x.end_ms or x.last_fail_ms or x.start_ms) >= s]
        if rel:
            b.append({"t": "h2", "text": t("sec.outages")})
            b.append(outage_table(c, rel))
        ev = [x for x in c.events() if s - 10 * MINUTE <= x["ts_ms"] <= e + 10 * MINUTE][:30]
        if ev:
            b.append({"t": "h2", "text": t("sec.events")})
            b.append({"t": "table", "head": [t("th.time"), t("th.provider"), t("th.event_id"), t("th.category")],
                      "rows": [[t.dt(x["ts_ms"]), free(x["provider"], 60) or "—",
                                str(x["event_id"]) if x["event_id"] is not None else "—",
                                free(x["category"], 30) or "—"] for x in ev],
                      "widths": [1.5, 2.4, 0.8, 1.2], "align": "llrl"})
        notes = [r for r in c.staff + c.changes if s - 30 * MINUTE <= r["ts_ms"] <= e + 30 * MINUTE]
        if notes:
            b.append({"t": "h2", "text": t("sec.staff")})
            b.append({"t": "table", "head": [t("th.time"), t("th.report")],
                      "rows": [[t.dt(r["ts_ms"], False), record_text(r)] for r in notes[:30]],
                      "widths": [1.3, 4], "align": "ll"})
    b.extend(limitations(c))
    return d


def record_text(r: dict) -> str:
    d = r.get("data") or {}
    cat = d.get("category") or d.get("type") or d.get("issue") or d.get("kind")
    note = d.get("note") or d.get("notes") or d.get("text") or d.get("description")
    parts = [free(cat, 60), free(note, 240)]
    return " — ".join(p for p in parts if p) or "—"


def isp(c: Ctx) -> dict:
    t = c.t
    d = _doc(c, "isp")
    b = d["blocks"]
    keep, other = c.isp_intervals()
    b.append({"t": "p", "text": t("s.isp_intro", site=c.site)})
    b.append({"t": "note", "text": t("s.isp_scope"), "tone": "info"})
    if not keep:
        b.append({"t": "p", "text": t("s.isp_none")})
    else:
        rows = []
        for it in keep[:80]:
            ev = it.evidence or {}
            rows.append([t.short(it.path),
                         f"{t.dt(it.start_ms)}\n{t.utc(it.start_ms)}",
                         f"{t.dt(it.end_ms)}\n{t.utc(it.end_ms)}" if it.end_ms else "—",
                         t.dur(it.duration_ms) + ("" if it.precise else f"\n({t('s.minute')})"),
                         gw_text(t, ev), direct_text(t, ev), dns_text(t, ev), wan_text(t, ev),
                         other_text(t, ev)])
        b.append({"t": "h2", "text": t("sec.outages")})
        b.append({"t": "table", "head": [t("path"), t("th.first_fail"), t("th.recovered"), t("th.duration"),
                                         t("th.gateway"), t("th.direct"), t("th.dns"), t("th.wan"),
                                         t("th.other_path")],
                  "rows": rows, "widths": [0.7, 1.45, 1.45, 0.75, 1.0, 0.95, 0.8, 1.0, 0.65],
                  "align": "lllllllll", "small": True})
        b.append({"t": "h2", "text": t("sec.request")})
        b.append({"t": "p", "text": t("s.isp_request")})
    if other:
        b.append({"t": "small", "text": t("s.isp_excluded", n=other)})
    b.append({"t": "h2", "text": t("sec.method")})
    b.append({"t": "small", "text": t("s.method")})
    b.append({"t": "small", "text": t("timezone")})
    lim = [lim_text(t, k, kw) for k, kw in c.sc.limits
           if k in ("l.minute_only", "l.no_wan", "l.capped", "l.fallback", "l.outside", "l.site_unrecorded")]
    unconfirmed = sum(1 for it in keep if (it.evidence or {}).get("site") != "confirmed")
    if unconfirmed:
        lim.append(t("l.site_unconfirmed", n=unconfirmed))
    if lim:
        b.append({"t": "h2", "text": t("sec.limitations")})
        b.append({"t": "bullets", "items": sorted(set(lim))})
    return d


def dns_text(t: Text, ev: dict) -> str:
    dn = ev.get("dns")
    if dn and dn.get("targets"):
        return t("s.direct", failed=dn["failed_targets"], total=dn["targets"])
    dm = ev.get("dns_minutes")
    if dm and (dm.get("ok") or dm.get("failed")):
        return f"{dm.get('failed', 0)}/{dm.get('ok', 0) + dm.get('failed', 0)} min"
    return t("not_measured")


INTERVENTION_WINDOW = DAY


def intervention_compare(c: Ctx, ts: int) -> tuple[list, int]:
    t = c.t
    got = c.compare(ts)
    if got is None:
        return [], 0
    span, before, after = got
    rows = []
    for p in PATHS:
        for label, f, fmt in (
                (t("m.availability"), lambda s: s.internet(p).availability if s.internet(p).rows else None, t.pct),
                (t("m.coverage"), lambda s: s.coverage(p) if s.internet(p).rows else 0.0, t.pct),
                (t("m.downtime"), lambda s: s.internet(p).down_ms if s.internet(p).rows else None, t.dur),
                (t("m.gateway_ms"), lambda s: s.acc(p, "gateway").latency, t.ms),
                (t("m.gateway_loss"), lambda s: s.acc(p, "gateway").loss_pct, t.pct),
                (t("m.tcp_ms"), lambda s: s.acc(p, "tcp").latency, t.ms),
                (t("m.dns_ms"), lambda s: s.acc(p, "dns").latency, t.ms)):
            vb, va = f(before), f(after)
            rows.append([t.path(p), label, fmt(vb) if vb is not None else t("not_measured"),
                         fmt(va) if va is not None else t("not_measured")])
    return rows, span


def intervention(c: Ctx) -> dict:
    t = c.t
    d = _doc(c, "intervention")
    b = d["blocks"]
    items = c.changes
    if c.record_id:
        items = [r for r in collect.records(c.db, "change", 0, 2 ** 62) if r["id"] == str(c.record_id)]
    if not items:
        b.append({"t": "p", "text": t("s.no_interventions")})
    else:
        b.append({"t": "h2", "text": t("sec.interventions")})
        b.append({"t": "table", "head": [t("th.time"), t("th.change")],
                  "rows": [[t.dt(r["ts_ms"], False), record_text(r)] for r in items[:60]],
                  "widths": [1.3, 4], "align": "ll"})
        b.append({"t": "chart", "chart": charts.strip(t, c.sc, CONTENT_W, markers=[r["ts_ms"] for r in items])})
        for r in items[:8]:
            rows, span = intervention_compare(c, r["ts_ms"])
            b.append({"t": "h2", "text": f"{t('sec.before_after')}: {t.dt(r['ts_ms'], False)} — {record_text(r)}"})
            if not rows:
                b.append({"t": "p", "text": t("not_measured")})
                continue
            b.append({"t": "small", "text": t("s.intervention_window", dur=t.dur(span))})
            b.append({"t": "table", "head": [t("path"), t("th.metric"), t("th.before"), t("th.after")],
                      "rows": rows, "widths": [1, 2.2, 1.2, 1.2], "align": "llrr"})
    b.extend(limitations(c))
    return d


def staff_state(t: Text, w: dict | None, path: str) -> str:
    if w is None:
        return t("s.not_reconstructed")
    cnt = (w["counts"].get(path) or {})
    parts = []
    for key, label in (("internet", "Internet"), ("gateway", t("th.gateway"))):
        x = cnt.get(key)
        if x and (x[0] or x[1]):
            st = t("st.up") if not x[1] else t("st.down") if not x[0] else t("st.mixed")
            parts.append(f"{label}: {st}, {t('th.success').lower()} {x[0]}/{x[0] + x[1]}")
    for key, x in sorted(cnt.items()):
        if key.startswith("device:") and (x[0] or x[1]):
            role = free(key[7:], 30)
            st = t("st.up") if not x[1] else t("st.down") if not x[0] else t("st.mixed")
            parts.append(f"{role}: {st}, {t('th.success').lower()} {x[0]}/{x[0] + x[1]}")
    spans = []
    for a, b2, n in (w.get("runs") or {}).get(path, [])[:3]:
        end = t.clock(b2, True) if b2 else "?"
        spans.append(t("st.down_span", a=t.clock(a, True), b=end))
    if spans:
        parts.insert(1 if parts else 0, ", ".join(spans))
    if (w.get("outside") or {}).get(path):
        parts.append(t("s.outside_short"))
    gap = w["gaps"].get(path)
    if gap:
        parts.append(t("s.gap_in_window", dur=t.dur(gap)))
    return "; ".join(parts) if parts else t("st.nodata")


def staff(c: Ctx) -> dict:
    t = c.t
    d = _doc(c, "staff")
    b = d["blocks"]
    b.append({"t": "lead", "text": t("s.staff_intro")})
    if not c.staff:
        b.append({"t": "p", "text": t("s.staff_none")})
    else:
        b.append(strip_block(c, markers=[r["ts_ms"] for r in c.staff]))
        rows = []
        wins = c.staff_windows()
        for r, w in zip(c.staff, wins + [None] * (len(c.staff) - len(wins))):
            rows.append([t.dt(r["ts_ms"], False), record_text(r), staff_state(t, w, "Ethernet"),
                         staff_state(t, w, "Wi-Fi")])
        b.append({"t": "h2", "text": t("sec.staff")})
        b.append({"t": "table", "head": [t("th.time"), t("th.report"), t.path("Ethernet"), t.path("Wi-Fi")],
                  "rows": rows, "widths": [1.1, 1.8, 2.0, 2.0], "align": "llll", "small": True})
    b.append({"t": "h2", "text": t("sec.gaps")})
    b.extend(gaps_block(c))
    b.extend(limitations(c))
    return d


BUILDERS = {"management": management, "technical": technical, "hourly": hourly, "weekly": weekly,
            "incident": incident, "isp": isp, "intervention": intervention, "staff": staff}
