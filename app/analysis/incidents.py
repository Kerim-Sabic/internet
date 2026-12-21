"""Incident episodes: open/confirm/recover hysteresis, relapse merge, timing bounds.

The engine hands the Book a list of active findings every evaluation. A finding is a dict:
  key (tuple, stable), domain, type, title, title_bs, paths, level, confidence, timing,
  evidence, contradictions, missing, action, next_test, alternatives, downtime (bool),
  absorbs (list of keys this finding may take over), extra (dict, optional).
level: 'confirmed' | 'degraded' | 'insufficient' | 'recovering'.
timing keys (optional): last_healthy_ms, first_failure_ms, confirmed_ms, last_failure_ms,
  first_recovery_ms.
"""
from __future__ import annotations

import hashlib

from .common import (CONFIRMED, DEGRADED, INSUFFICIENT, RECOVERED, RECOVERING, MAX_LIST, clip,
                     add_unique)

LEVEL_STATUS = {"confirmed": CONFIRMED, "degraded": DEGRADED, "insufficient": INSUFFICIENT,
                "recovering": RECOVERING}
MAX_RUNS = 32
MAX_CLOSED = 64
MICRO_MS = 10_000


def make_id(key: tuple, start: int) -> str:
    raw = "|".join(map(str, key)) + "|" + str(start)
    return "inc-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


class Incident:
    def __init__(self, f: dict, now: int):
        tm = f.get("timing") or {}
        self.key = f["key"]
        self.start = int(tm.get("first_failure_ms") or now)
        self.id = make_id(self.key, self.start)
        self.data: dict = {"id": self.id, "start_ms": self.start, "end_ms": None,
                           "opened_ms": now, "relapses": 0, "runs": [], "unknown_ms": 0,
                           "confirmed_ms": None, "micro": False, "merged_from": [],
                           "last_healthy_ms": None, "first_failure_ms": None, "last_failure_ms": None,
                           "first_recovery_ms": None, "confirmed_recovery_ms": None,
                           "interrupted": False}
        self.status = None
        self.run_open: list | None = None
        self.closed_at: int | None = None
        self.pending_close: int | None = None
        self.sig = None
        self.apply(f, now)

    # --------------------------------------------------------------- updates
    def apply(self, f: dict, now: int) -> None:
        d, tm = self.data, f.get("timing") or {}
        self.key = f["key"]
        for k in ("domain", "type", "title", "title_bs", "action", "next_test", "confidence"):
            if f.get(k):
                d[k] = clip(f[k]) if isinstance(f[k], str) else f[k]
        d["paths"] = sorted(set(d.get("paths", [])) | set(f.get("paths") or []))
        for k, src in (("evidence", "evidence"), ("contradictions", "contradictions"),
                       ("missing", "missing"), ("alternatives", "alternatives")):
            items = d.setdefault(k, [])
            for text in f.get(src) or []:
                add_unique(items, text)
        # Contradictions that are no longer true must not linger.
        if f.get("contradictions") is not None:
            d["contradictions"] = [clip(x) for x in f["contradictions"]][:MAX_LIST]
        if (f.get("extra") or {}).get("site_excluded"):
            # Once any failure evidence was not restaurant-qualified (details.site not True),
            # the episode stays excluded from definitive restaurant counts.
            d["site_excluded"] = True
        if "downtime" in f:
            d["downtime"] = bool(f["downtime"]) and not d.get("site_excluded")
        for k, v in (f.get("extra") or {}).items():
            d[k] = v
        level = f["level"]
        status = LEVEL_STATUS.get(level, DEGRADED)
        if d.get("last_healthy_ms") is None and tm.get("last_healthy_ms") is not None:
            d["last_healthy_ms"] = int(tm["last_healthy_ms"])
        ff = tm.get("first_failure_ms")
        if ff is not None and d.get("first_failure_ms") is None:
            d["first_failure_ms"] = int(ff)
        if level == "confirmed":
            if d["confirmed_ms"] is None:
                d["confirmed_ms"] = int(tm.get("confirmed_ms") or now)
            if self.run_open is None:
                self.run_open = [int(ff or now), int(tm.get("last_failure_ms") or ff or now)]
        if tm.get("last_failure_ms") is not None:
            d["last_failure_ms"] = max(int(tm["last_failure_ms"]), d.get("last_failure_ms") or 0)
            if self.run_open is not None:
                self.run_open[1] = max(self.run_open[1], int(tm["last_failure_ms"]))
        if level == "recovering":
            if d["confirmed_ms"] is None:
                status = DEGRADED
            if self.run_open is not None:
                self._close_run(int(tm.get("first_recovery_ms") or now))
            d["first_recovery_ms"] = int(tm.get("first_recovery_ms") or d.get("first_recovery_ms") or now)
        elif level == "confirmed" and self.status == RECOVERING:
            # Failure returned before recovery was confirmed: same episode, preserved.
            d["relapses"] += 1
            d["first_recovery_ms"] = None
        if d["confirmed_ms"] is not None and status == DEGRADED and level != "insufficient":
            status = RECOVERING if level == "recovering" else CONFIRMED
        self.status = status
        self.pending_close = None
        d["status"] = status

    def _close_run(self, recovery: int) -> None:
        a, b = self.run_open
        runs = self.data["runs"]
        runs.append([a, b, max(recovery, b)])
        if len(runs) > MAX_RUNS:
            runs[0:2] = [[runs[0][0], runs[1][1], runs[1][2]]]
            self.data["runs_merged"] = self.data.get("runs_merged", 0) + 1
        self.run_open = None

    def clear(self, now: int, f: dict | None, hold_ms: int) -> None:
        """Finding absent. Recovery is confirmed once absent for hold_ms."""
        d = self.data
        tm = (f or {}).get("timing") or {}
        if self.status not in (RECOVERING,):
            if self.status in (INSUFFICIENT, DEGRADED) and d["confirmed_ms"] is None:
                self._finish(now, tm)
                return
            if self.run_open is not None:
                self._close_run(int(tm.get("first_recovery_ms") or now))
            d.setdefault("first_recovery_ms", None)
            d["first_recovery_ms"] = d["first_recovery_ms"] or int(tm.get("first_recovery_ms") or now)
            self.status = d["status"] = RECOVERING
            self.pending_close = now
            if hold_ms <= 0:
                self._finish(now, tm)
            return
        if self.pending_close is None:
            self.pending_close = now
        if now - self.pending_close >= hold_ms or tm.get("recovered_ms"):
            self._finish(now, tm)

    def _finish(self, now: int, tm: dict) -> None:
        d = self.data
        if self.run_open is not None:
            self._close_run(int(tm.get("first_recovery_ms") or now))
        rec = int(tm.get("recovered_ms") or now)
        d["first_recovery_ms"] = d.get("first_recovery_ms") or int(tm.get("first_recovery_ms") or rec)
        d["confirmed_recovery_ms"] = max(rec, d["first_recovery_ms"])
        # The episode ends when service returned; confirmation time is reported separately.
        d["end_ms"] = max(d["first_recovery_ms"], d["start_ms"])
        self.status = d["status"] = RECOVERED
        self.closed_at = now

    def unresolved(self, now: int, reason: str) -> None:
        """Evidence stopped before recovery was observed: end at the last failure, no recovery."""
        d = self.data
        if self.run_open is not None:
            a, b = self.run_open
            d["runs"].append([a, b, None])
            self.run_open = None
        d["end_ms"] = max(d["start_ms"], d.get("last_failure_ms") or d["start_ms"])
        d["interrupted"] = True
        add_unique(d.setdefault("missing", []), reason)
        self.status = d["status"] = INSUFFICIENT
        self.closed_at = now

    def reopen(self, f: dict, now: int) -> None:
        d = self.data
        d["relapses"] += 1
        d["end_ms"] = None
        d["confirmed_recovery_ms"] = None
        d["first_recovery_ms"] = None
        self.closed_at = None
        self.status = None
        self.apply(f, now)

    def gap(self, a: int, b: int) -> None:
        d = self.data
        d["unknown_ms"] += max(0, b - a)
        add_unique(d.setdefault("missing", []),
                   "Monitoring was interrupted during this incident; that time is unknown, not downtime.")

    # --------------------------------------------------------------- output
    def render(self, now_obs: int | None) -> dict:
        d = dict(self.data)
        runs = [list(r) for r in d["runs"]]
        if self.run_open is not None:
            runs.append([self.run_open[0], self.run_open[1], None])
        lh = d.get("last_healthy_ms")
        down = dmin = dmax = 0
        for a, b, r in runs:
            dmin += max(0, b - a)
            down += max(0, (r if r is not None else b) - a)
            dmax += max(0, (r if r is not None else b) - a)
        if runs and lh is not None:
            dmax += max(0, runs[0][0] - lh)
        unk = d.get("unknown_ms", 0)
        down, dmin = max(0, down - unk), max(0, dmin - unk)
        dmax = max(down, dmax)
        counted = d.get("downtime") and d.get("confirmed_ms") is not None
        d["downtime_ms"] = down if counted else 0
        d["downtime_min_ms"] = dmin if counted else 0
        d["downtime_max_ms"] = (dmax if lh is not None else None) if counted else 0
        d["observed_failure_ms"] = down
        d["interruptions"] = len(runs)
        d["runs"] = runs
        ff = d.get("first_failure_ms") or d["start_ms"]
        d["start_uncertainty_ms"] = (ff - lh) if lh is not None else None
        fr = d.get("first_recovery_ms")
        lf = d.get("last_failure_ms")
        d["end_uncertainty_ms"] = (fr - lf) if (fr is not None and lf is not None) else None
        d["ongoing"] = d["end_ms"] is None
        end = d["end_ms"] if d["end_ms"] is not None else (lf or now_obs or d["start_ms"])
        d["duration_ms"] = max(0, end - d["start_ms"])
        d["micro"] = bool(d["end_ms"] is not None and d["duration_ms"] < MICRO_MS)
        d["status"] = self.status
        return d


class Book:
    def __init__(self, merge_ms: int = 120_000, hold_ms: int = 0):
        self.merge_ms, self.hold_ms = merge_ms, hold_ms
        self.open: dict[tuple, Incident] = {}
        self.closed: list[Incident] = []

    def _find_absorbable(self, f: dict) -> Incident | None:
        for k in f.get("absorbs") or []:
            inc = self.open.get(tuple(k))
            if inc is not None:
                return inc
        return None

    def apply(self, findings: list[dict], now: int, now_obs: int | None = None) -> list[dict]:
        seen = set()
        changed: list[Incident] = []
        for f in findings:
            key = tuple(f["key"])
            f["key"] = key
            seen.add(key)
            inc = self.open.get(key)
            if f["level"] == "hold":
                continue
            if f["level"] == "recovered":
                if inc is not None:
                    for k in ("evidence",):
                        for text in f.get(k) or []:
                            add_unique(inc.data.setdefault(k, []), text)
                    inc._finish(now, f.get("timing") or {})
                    del self.open[key]
                    self.closed.append(inc)
                    changed.append(inc)
                continue
            if f["level"] == "unresolved":
                if inc is not None:
                    inc.apply({**f, "level": "insufficient"}, now)
                    inc.unresolved(now, (f.get("missing") or ["Checks stopped before recovery was observed."])[0])
                    del self.open[key]
                    self.closed.append(inc)
                    changed.append(inc)
                continue
            if inc is None:
                inc = self._find_absorbable(f)
                if inc is not None:
                    old = inc.key
                    del self.open[old]
                    inc.data["merged_from"] = (inc.data["merged_from"] + ["|".join(map(str, old))])[-8:]
                    inc.apply(f, now)
                    self.open[key] = inc
                    for k in f.get("absorbs") or []:
                        other = self.open.get(tuple(k))
                        if other is not None and other is not inc:
                            self._merge_into(other, inc, now)
                            changed.append(other)
                    changed.append(inc)
                    continue
            if inc is None:
                if f["level"] == "recovering":
                    continue
                inc = self._relapse(key, f, now)
                if inc is None:
                    inc = Incident(f, now)
                self.open[key] = inc
            else:
                inc.apply(f, now)
            changed.append(inc)
        absorber = {}
        for f in findings:
            if f["level"] in ("confirmed", "degraded", "insufficient", "recovering"):
                for k in f.get("absorbs") or []:
                    absorber.setdefault(tuple(k), f["key"])
        for key in list(self.open):
            if key in seen or key not in self.open:
                continue
            inc = self.open[key]
            host = self.open.get(absorber.get(key))
            if host is not None and host is not inc:
                self._merge_into(inc, host, now)
                changed += [inc, host]
                continue
            inc.clear(now, None, self.hold_ms)
            changed.append(inc)
            if inc.status == RECOVERED:
                del self.open[key]
                self.closed.append(inc)
        if len(self.closed) > MAX_CLOSED:
            self.closed = self.closed[-MAX_CLOSED:]
        return self._emit(changed, now_obs)

    def _relapse(self, key: tuple, f: dict, now: int) -> Incident | None:
        tm = f.get("timing") or {}
        start = int(tm.get("first_failure_ms") or now)
        ident = (f.get("extra") or {}).get("identity")
        for inc in reversed(self.closed):
            if ident and inc.data.get("identity") and ident != inc.data["identity"]:
                continue  # never merge across an adapter generation or recorder session change
            if inc.key == key and inc.data["end_ms"] is not None and \
                    0 <= start - inc.data["end_ms"] <= self.merge_ms:
                self.closed.remove(inc)
                inc.reopen(f, now)
                return inc
        return None

    def _merge_into(self, other: Incident, into: Incident, now: int) -> None:
        del self.open[other.key]
        d = other.data
        d["merged_into"] = into.id
        d["title"] = clip("Merged into: " + str(into.data.get("title", "")))
        d["downtime"] = False
        other._finish(now, {})
        into.data["merged_from"] = (into.data["merged_from"] + [other.id])[-8:]
        if other.data.get("last_healthy_ms") is not None:
            lh = into.data.get("last_healthy_ms")
            into.data["last_healthy_ms"] = min(lh, other.data["last_healthy_ms"]) if lh else \
                other.data["last_healthy_ms"]
        self.closed.append(other)

    def instant(self, f: dict, start: int, end: int, now: int) -> list[dict]:
        """An episode known only after the fact (gap, clock step): opened and closed at once.

        Overlapping or adjacent (within 5 s) monitor episodes of the same domain are merged.
        """
        last = getattr(self, "last_instant", None)
        if last is not None and last.data.get("domain") == f.get("domain") and                 last.data["start_ms"] - 5000 <= start <= (last.data["end_ms"] or start) + 5000:
            d = last.data
            old_a, old_b = d["start_ms"], d["end_ms"]
            # Only unobserved time counts as unknown; observed time between markers does not.
            added = max(0, end - max(start, old_b)) + max(0, min(end, old_a) - start)
            d["unknown_ms"] = d.get("unknown_ms", 0) + added
            d["start_ms"] = min(old_a, start)
            d["first_failure_ms"] = d["start_ms"]
            d["end_ms"] = d["first_recovery_ms"] = d["confirmed_recovery_ms"] = max(old_b, end)
            for text in f.get("evidence") or []:
                add_unique(d.setdefault("evidence", []), text)
            return self._emit([last], None)
        f = {**f, "key": tuple(f["key"]) + (start,),
             "timing": {"first_failure_ms": start, **(f.get("timing") or {})}}
        inc = Incident(f, now)
        inc.data["first_recovery_ms"] = end
        inc.data["confirmed_recovery_ms"] = end
        inc.data["end_ms"] = max(start, end)
        inc.status = inc.data["status"] = f.get("final_status", RECOVERED)
        inc.closed_at = now
        self.last_instant = inc
        self.closed.append(inc)
        if len(self.closed) > MAX_CLOSED:
            self.closed = self.closed[-MAX_CLOSED:]
        return self._emit([inc], None)

    def note(self, text: str) -> list[dict]:
        out = []
        for inc in self.open.values():
            add_unique(inc.data.setdefault("missing", []), text)
            out.append(inc)
        return self._emit(out, None)

    def gap(self, a: int, b: int) -> list[dict]:
        out = []
        for inc in self.open.values():
            inc.gap(a, b)
            out.append(inc)
        return self._emit(out, None)

    def _emit(self, items: list[Incident], now_obs: int | None) -> list[dict]:
        out, done = [], set()
        for inc in items:
            if inc.id in done:
                continue
            done.add(inc.id)
            r = inc.render(now_obs)
            sig = (r["status"], r.get("title"), r.get("confidence"), r["end_ms"],
                   r.get("confirmed_ms"), r.get("first_recovery_ms"), r["interruptions"],
                   r["relapses"], tuple(r.get("evidence", [])), tuple(r.get("missing", [])),
                   tuple(r.get("contradictions", [])), tuple(r["paths"]), r.get("last_failure_ms"),
                   r["unknown_ms"])
            if sig != inc.sig:
                inc.sig = sig
                out.append(r)
        return out

    def snapshot(self) -> list[dict]:
        return [i.render(None) for i in self.open.values()]
