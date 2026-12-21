"""Streaming correlation engine. Engine().feed(samples, now_ms) -> incident upserts.

Ingest keeps bounded per-path/per-series state; app.analysis.rules turns that state into
findings; app.analysis.incidents applies hysteresis, relapse merge and timing bounds.
"""
from __future__ import annotations

from collections import deque

from . import netrules, rules
from .common import (ACTIVE_SITE, PROBE_KINDS, details, ts)
from .incidents import Book
from .stats import gap_interval
from .tracker import Tracker

MAX_TRACKERS = 256
MAX_EPOCHS = 128
DERIVED = ("internet", "service")
UNANSWERED = ("TIMEOUT", "NETWORK_UNREACHABLE", "HOST_UNREACHABLE")
PATH_NAMES = ("Ethernet", "Wi-Fi")


class LinkState:
    __slots__ = ("path", "up", "absent", "ever_up", "site_ok", "last_up_t", "down_t", "up_t",
                 "up_run", "down_run", "guid", "index", "address", "gateway", "speed", "max_speed",
                 "site_state", "last_t", "episode", "ssid", "vpn", "had_address", "addr_bad_t",
                 "addr_bad_run", "last_good_site", "dock_t", "dock_from")

    def __init__(self, path: str):
        self.path = path
        self.up = None
        self.absent = False
        self.ever_up = False
        self.site_ok = None
        self.last_up_t = self.down_t = self.up_t = self.last_t = None
        self.up_run = self.down_run = 0
        self.guid = self.address = self.gateway = self.site_state = self.ssid = ""
        self.index = 0
        self.speed = self.max_speed = None
        self.episode = None
        self.vpn = False
        self.had_address = False
        self.addr_bad_t = None
        self.addr_bad_run = 0
        self.last_good_site = False
        self.dock_t = None
        self.dock_from = ""


class Engine:
    """Deterministic: identical input sequences give identical output. No clock reads."""

    def __init__(self, merge_seconds: float = 120, *, stall_seconds: float = 20,
                 unresolved_seconds: float = 300, hold_seconds: float = 0):
        self.merge_ms = int(merge_seconds * 1000)
        self.stall_ms = int(stall_seconds * 1000)
        self.unresolved_ms = int(unresolved_seconds * 1000)
        self.book = Book(self.merge_ms, int(hold_seconds * 1000))
        self.trackers: dict[tuple, Tracker] = {}
        self.links = {p: LinkState(p) for p in PATH_NAMES}
        self.wifi = {"bssid": "", "ssid": "", "rssi": deque(maxlen=12), "roams": deque(maxlen=16),
                     "last_t": None}
        self.counters = {p: deque(maxlen=6) for p in PATH_NAMES}
        self.switch: dict[int, deque] = {}
        self.router: deque = deque(maxlen=8)
        self.events: deque = deque(maxlen=96)
        self.busy: deque = deque(maxlen=32)
        self.health: deque = deque(maxlen=8)
        # Raw TCP outcomes per (path, session, epoch_ms): used to re-check derived quorum rows.
        self.epochs: dict[tuple, dict] = {}
        self.last_now = None
        self.last_sample_t = None
        self.first_sample_t = None
        self.source_error_t = None
        self.stats = {"samples": 0, "late": 0, "gaps": 0, "clock_steps": 0, "feeds": 0,
                      "ignored": 0, "quorum_rejected": 0, "clock_suspect": 0}

    # ----------------------------------------------------------------- public
    def feed(self, samples: list[dict], now_ms: int) -> list[dict]:
        now = int(now_ms)
        self.stats["feeds"] += 1
        out: list[dict] = []
        if self.last_now is not None and now < self.last_now - 2000:
            self.stats["clock_steps"] += 1
            out += self.book.instant(rules.clock_finding(self.last_now, now), now, now, now)
            for t in self.trackers.values():
                t.gap()
        self.last_now = now if self.last_now is None else max(self.last_now, now) \
            if now >= self.last_now - 2000 else now
        rows = sorted((s for s in samples if isinstance(s, dict)),
                      key=lambda s: (s.get("kind") in DERIVED, ts(s), int(s.get("finished_ms") or 0),
                                     str(s.get("kind")), str(s.get("path")), str(s.get("target"))))
        for s in rows:
            out += self._ingest(s, now)
        findings = netrules.evaluate(self, now)
        out += self.book.apply(findings, now, self.last_sample_t)
        self._evict(now)
        return self._dedupe(out)

    def statistics(self, samples: list[dict], start_ms: int, end_ms: int, **kw) -> dict:
        from .stats import statistics
        return statistics(samples, start_ms, end_ms, **kw)

    def state(self) -> dict:
        """Current per-domain status for display: trackers, links and open incidents."""
        return {"trackers": [t.snapshot() for t in sorted(self.trackers.values(),
                                                           key=lambda t: t.key)],
                "links": {p: {"up": l.up, "ever_up": l.ever_up, "site_state": l.site_state,
                              "speed_mbps": l.speed, "absent": l.absent}
                          for p, l in self.links.items()},
                "open": self.book.snapshot(), "stats": dict(self.stats)}

    # ----------------------------------------------------------------- ingest
    def _ingest(self, s: dict, now: int) -> list[dict]:
        self.stats["samples"] += 1
        kind = s.get("kind")
        t = ts(s)
        if t > now + 5000:
            self.stats["ignored"] += 1
            return []
        if kind != "event":
            self.last_sample_t = t if self.last_sample_t is None else max(self.last_sample_t, t)
            if self.first_sample_t is None:
                self.first_sample_t = t
        if kind == "gap":
            return self._gap(s, now)
        if s.get("outcome") == "MONITORING_GAP" and kind != "event":
            self.busy.append(t)
            return []
        if kind == "link":
            self._link(s, t)
        elif kind == "wifi":
            self._wifi(s, t)
        elif kind == "counters":
            self._counters(s, t)
        elif kind == "event":
            self._event(s, t)
        elif kind == "health":
            self.health.append((t, s.get("outcome"), dict(details(s))))
        elif kind == "switch":
            self._switch(s, t)
        elif kind == "router":
            self._router(s, t)
        elif kind in PROBE_KINDS:
            delay = s.get("delay_ms")
            if isinstance(delay, (int, float)) and delay > 2000:
                self.busy.append(t)
            if kind not in DERIVED and self._clock_suspect(s):
                self.stats["clock_suspect"] += 1
                s = {**s, "outcome": "TARGET_UNVERIFIED", "verification": "UNVERIFIED",
                     "details": dict(details(s), clock_suspect=True)}
            if kind in ("tcp", "tcp6"):
                self._epoch_note(s)
            elif kind == "internet" and s.get("outcome") != "SUCCESS":
                s = self._check_quorum(s)
            key = (s.get("path") or "System", kind, str(s.get("target")))
            tr = self.trackers.get(key)
            if tr is None:
                tr = self.trackers[key] = Tracker(*key, interval=int(s.get("interval_ms") or 1000))
            before = tr.late
            tr.update(s)
            self.stats["late"] += tr.late - before
        return []

    @staticmethod
    def _clock_suspect(s: dict) -> bool:
        """Wall span of the check disagrees with its own monotonic runtime (elapsed_ms): the wall
        clock moved during the check, so its timing cannot support a failure decision."""
        el, a, b = s.get("elapsed_ms"), s.get("started_ms"), s.get("finished_ms")
        if not all(isinstance(v, (int, float)) for v in (el, a, b)) or el <= 0:
            return False
        return abs((b - a) - el) > 2500

    @staticmethod
    def _epoch_key(s: dict) -> tuple | None:
        d = details(s)
        if d.get("epoch_ms") is None:
            return None
        return (s.get("path"), d.get("session"), int(d["epoch_ms"]), s.get("generation"))

    def _epoch_note(self, s: dict) -> None:
        key = self._epoch_key(s)
        if key is None:
            return
        e = self.epochs.get(key)
        if e is None:
            if len(self.epochs) >= MAX_EPOCHS:
                del self.epochs[min(self.epochs, key=lambda k: k[2])]
            e = self.epochs[key] = {"ok": set(), "unanswered": set(), "refused": set(), "other": set()}
        out = s.get("outcome")
        target = str(s.get("target"))
        usable = s.get("verification") == "VERIFIED" and s.get("baseline")
        if out == "SUCCESS" and usable:
            e["ok"].add(target)
        elif out in UNANSWERED and usable:
            e["unanswered"].add(target)
        elif out == "CONNECTION_REFUSED":
            e["refused"].add(target)
        else:
            e["other"].add(target)

    def _aligned_raw(self, s: dict) -> dict | None:
        """Without epoch fields: raw TCP rows of the same path within 1.5 s of the verdict."""
        t0 = ts(s)
        e = {"ok": set(), "unanswered": set(), "refused": set(), "other": set()}
        for tr in self.trackers.values():
            if tr.path != s.get("path") or tr.kind not in ("tcp", "tcp6") or tr.last_t is None:
                continue
            if abs(tr.last_t - t0) > 1500 or tr.generation != s.get("generation"):
                continue
            out = tr.last.get("outcome")
            usable = tr.last.get("verification") == "VERIFIED" and tr.last.get("baseline")
            if out == "SUCCESS" and usable:
                e["ok"].add(tr.target)
            elif out in UNANSWERED and usable:
                e["unanswered"].add(tr.target)
            elif out == "CONNECTION_REFUSED":
                e["refused"].add(tr.target)
        return e if any(e.values()) else None

    def _check_quorum(self, s: dict) -> dict:
        """A derived 'down' verdict stands only if raw rows of the same path, session and epoch
        show >=2 distinct unanswered destinations, no success and no refusal. A refusal is a
        reply from the destination or a middlebox and never supports an Internet outage."""
        if s.get("outcome") not in ("NETWORK_UNREACHABLE", "TIMEOUT", "HOST_UNREACHABLE"):
            return s
        key = self._epoch_key(s)
        e = self.epochs.get(key) if key else None
        if key is None:
            e = self._aligned_raw(s)
        reason = None
        if e is None:
            reason = "No raw destination rows from the same epoch were available to confirm the verdict."
        elif e["refused"]:
            reason = "A destination or middlebox refused a connection in the same epoch."
        elif e["ok"]:
            reason = "A destination replied in the same epoch."
        elif len(e["unanswered"]) < 2:
            reason = "Fewer than two distinct destinations went unanswered in the same epoch."
        if reason is None:
            return s
        self.stats["quorum_rejected"] += 1
        d = dict(details(s), quorum_rejected=reason)
        return {**s, "outcome": "TARGET_UNVERIFIED", "verification": "UNVERIFIED", "details": d}

    def _gap(self, s: dict, now: int) -> list[dict]:
        self.stats["gaps"] += 1
        a, b = gap_interval(s)
        cat = details(s).get("category")
        if b > a or cat in ("clock_adjustment", "restart", "recording_resumed"):
            for tr in self.trackers.values():
                tr.gap()
        out = self.book.gap(a, b) if b > a else []
        if cat == "clock_adjustment":
            out += self.book.note("The wall clock was adjusted during this incident; durations "
                                  "spanning the adjustment are approximate.")
        out += self.book.instant(rules.gap_finding(self, s, a, b), a, b, now)
        return out

    def _link(self, s: dict, t: int) -> None:
        d = details(s)
        path = s.get("path")
        if path not in self.links:
            return
        L = self.links[path]
        if L.last_t is not None and t < L.last_t:
            return
        L.last_t = t
        up = bool(d.get("up")) and not d.get("absent")
        L.absent = bool(d.get("absent"))
        site_state = str(d.get("site_state") or s.get("verification") or "")
        L.site_state = site_state
        L.site_ok = site_state in ACTIVE_SITE
        guid = str(d.get("guid") or "")
        if up and L.guid and guid and guid != L.guid and path == "Ethernet":
            L.dock_t, L.dock_from = t, L.guid
            self.events.append((t, "adapter_changed", path, {}))
        if up:
            L.guid = guid or L.guid
            L.index = d.get("index") or L.index
        L.ssid = str(d.get("ssid") or "")
        L.vpn = bool(d.get("vpn_active")) or site_state == "VPN_INTERFERENCE"
        speed = d.get("speed_mbps")
        if up and isinstance(speed, (int, float)) and speed > 0:
            L.speed = float(speed)
            L.max_speed = max(L.max_speed or 0.0, float(speed))
        address = str(d.get("address") or "")
        bad_addr = up and (site_state in ("SELF_ASSIGNED_ADDRESS", "NO_ADDRESS", "NO_GATEWAY") or
                           address.startswith("169.254.") or
                           s.get("outcome") == "SELF_ASSIGNED_ADDRESS")
        if up and not bad_addr and address:
            L.had_address = True
            L.address, L.gateway = address, str(d.get("gateway") or "")
        if bad_addr:
            if L.addr_bad_run == 0:
                L.addr_bad_t = t
            L.addr_bad_run += 1
        else:
            L.addr_bad_run = 0
            L.addr_bad_t = None
        if up:
            if L.up is False or L.up is None:
                L.up_run = 0
                L.up_t = t
            L.up_run += 1
            L.down_run = 0
            L.last_up_t = t
            if not bad_addr:
                # Restaurant counts need the confirmed-site flag, not only an active state.
                L.last_good_site = bool(L.site_ok) and d.get("site") is True
            L.ever_up = True
        else:
            if L.up:
                L.down_t = t
                L.down_run = 0
            L.down_run += 1
            L.up_run = 0
        L.up = up

    def _wifi(self, s: dict, t: int) -> None:
        d = details(s)
        w = self.wifi
        if s.get("outcome") != "SUCCESS":
            return
        bssid, ssid = str(d.get("bssid") or ""), str(d.get("ssid") or "")
        if w["bssid"] and bssid and bssid != w["bssid"] and ssid == w["ssid"]:
            if not w["roams"] or t - w["roams"][-1] > 2000:
                w["roams"].append(t)
        w["bssid"], w["ssid"], w["last_t"] = bssid or w["bssid"], ssid or w["ssid"], t
        rssi = d.get("rssi_dbm")
        if isinstance(rssi, (int, float)):
            w["rssi"].append((t, float(rssi)))

    def _counters(self, s: dict, t: int) -> None:
        d = details(s)
        path = s.get("path")
        if path not in self.counters or d.get("delta_state") not in ("ok", "rollover"):
            return
        errs = sum(int(d.get(k) or 0) for k in ("rx_errors_delta", "tx_errors_delta"))
        disc = sum(int(d.get(k) or 0) for k in ("rx_discards_delta", "tx_discards_delta"))
        pk = sum(int(d.get(k) or 0) for k in ("rx_packets_delta", "tx_packets_delta"))
        self.counters[path].append((t, errs, disc, pk))

    def _event(self, s: dict, t: int) -> None:
        d = details(s)
        cat = str(d.get("category") or s.get("target") or "event").lower()
        if cat == "source_error":
            self.source_error_t = t
        if cat == "wlan_roam" or (cat == "roam" and s.get("path") == "Wi-Fi"):
            w = self.wifi
            if not w["roams"] or t - w["roams"][-1] > 2000:
                w["roams"].append(t)
        safe = {k: d.get(k) for k in ("provider", "event_id", "before", "after", "trigger")
                if isinstance(d.get(k), (str, int, float, bool))}
        self.events.append((t, cat, s.get("path") or "System", safe))

    def _switch(self, s: dict, t: int) -> None:
        d = details(s)
        try:
            port = int(d.get("port", s.get("target")))
        except (TypeError, ValueError):
            return
        q = self.switch.get(port)
        if q is None:
            if len(self.switch) >= 64:
                return
            q = self.switch[port] = deque(maxlen=8)
        delta = d.get("error_delta")
        q.append((t, int(delta) if isinstance(delta, (int, float)) else None,
                  str(d.get("link")) if d.get("link") is not None else None))

    def _router(self, s: dict, t: int) -> None:
        d = details(s)
        los = d.get("los") if isinstance(d.get("los"), bool) else None
        wan = str(d.get("wan")).lower() if d.get("wan") is not None else None
        self.router.append((t, los, wan))

    # ----------------------------------------------------------------- upkeep
    def tracker_list(self, path: str | None = None, kind: str | tuple | None = None):
        kinds = (kind,) if isinstance(kind, str) else kind
        return [t for t in self.trackers.values()
                if (path is None or t.path == path) and (kinds is None or t.kind in kinds)]

    def recent_events(self, start: int, end: int, cats: tuple = ()) -> list[tuple]:
        return [e for e in self.events if start <= e[0] <= end and (not cats or e[1] in cats)]

    def _evict(self, now: int) -> None:
        for t in self.trackers.values():
            t.tick(now)
        if len(self.trackers) <= MAX_TRACKERS:
            return
        idle = sorted((t for t in self.trackers.values() if t.episode is None),
                      key=lambda t: t.last_seen_t or 0)
        for t in idle[:len(self.trackers) - MAX_TRACKERS]:
            del self.trackers[t.key]

    @staticmethod
    def _dedupe(items: list[dict]) -> list[dict]:
        last: dict[str, int] = {}
        for i, r in enumerate(items):
            last[r["id"]] = i
        return [r for i, r in enumerate(items) if last[r["id"]] == i]
