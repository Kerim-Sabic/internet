"""Per-series state machine with separate warning, confirmation and recovery hysteresis.

One Tracker follows one (path, kind, target). It consumes classified samples in time order
and keeps O(1) state plus a short ring. Late rows (older than the last applied row) are
counted but never rewind a decision.
"""
from __future__ import annotations

from collections import deque

from .common import (CONFIRMED, DEGRADED, FAIL, HEALTHY, INSUFFICIENT, LATE, OBSERVING, OK,
                     RECOVERED, RECOVERING, UNK, classify, details, ts, weak_failure)
from .stats import RobustBaseline

MAX_RUNS = 24


class Tracker:
    __slots__ = ("key", "path", "kind", "target", "role", "interval", "warn", "confirm", "recover",
                 "recover_ms", "quiet_ms", "status", "last_t", "last_ok_t", "last_fail_t",
                 "fail_run", "fail_run_start", "ok_run", "ok_run_start", "weak_run", "weak_start",
                 "late_run", "unknown_run", "recent", "latency", "episode", "last", "late", "blips",
                 "generation", "slow", "has_baseline", "seen", "last_seen_t", "relapses",
                 "last_episode", "session", "run_refused", "run_unanswered", "cut", "resets")

    def __init__(self, path: str, kind: str, target: str, interval: int = 1000):
        self.key = (path, kind, target)
        self.path, self.kind, self.target = path, kind, target
        self.role = ""
        self.interval = max(250, int(interval or 1000))
        slow = self.interval >= 4000
        self.warn = 2
        self.confirm = 2 if slow else 3
        self.recover = 2 if slow else 3
        self.recover_ms = max(2 * self.interval, 3000)
        self.quiet_ms = max(60_000, 6 * self.interval)
        self.status = HEALTHY
        self.last_t = self.last_ok_t = self.last_fail_t = None
        self.fail_run = self.ok_run = self.weak_run = self.late_run = self.unknown_run = 0
        self.fail_run_start = self.ok_run_start = self.weak_start = None
        self.recent: deque[str] = deque(maxlen=20)
        self.latency = RobustBaseline()
        self.episode: dict | None = None
        self.last: dict = {}
        self.late = self.blips = self.relapses = 0
        self.generation = None
        self.slow = False
        self.has_baseline = False
        self.seen = 0
        self.last_seen_t = None
        self.last_episode: dict | None = None
        self.session = None
        self.run_refused = self.run_unanswered = 0
        self.cut: dict | None = None
        self.resets = 0

    # ----------------------------------------------------------------- feeding
    def update(self, s: dict) -> bool:
        """Apply one row. Returns True when the status changed."""
        t = ts(s)
        self.seen += 1
        self.last_seen_t = t if self.last_seen_t is None else max(self.last_seen_t, t)
        if self.last_t is not None and t < self.last_t:
            self.late += 1
            return False
        d = details(s)
        self.role = str(d.get("role") or ",".join(d.get("roles") or []) or self.role)
        self.interval = max(250, int(s.get("interval_ms") or self.interval))
        gen = s.get("generation")
        session = d.get("session")
        if (self.generation is not None and gen != self.generation) or \
                (self.session is not None and session is not None and session != self.session):
            self._reset_identity(t)
        self.generation = gen
        self.session = session if session is not None else self.session
        self.last_t = t
        self.last = {"t": t, "outcome": s.get("outcome"), "verification": s.get("verification"),
                     "latency_ms": s.get("latency_ms"), "index": d.get("index"),
                     "source": d.get("source"), "guid": d.get("guid"),
                     "route": d.get("route") if isinstance(d.get("route"), dict) else None,
                     "site_state": d.get("site_state"), "site": d.get("site"), "baseline": bool(s.get("baseline")),
                     "generation": gen, "session": session, "epoch_ms": d.get("epoch_ms")}
        before = self.status
        c = classify(s)
        if c == FAIL and not s.get("baseline"):
            c = UNK
        self.recent.append(c)
        if c in (OK, LATE):
            self._ok(t, s, c)
        elif c == FAIL:
            if s.get("outcome") == "CONNECTION_REFUSED":
                self.run_refused += 1
            else:
                self.run_unanswered += 1
            self._fail(t)
        elif weak_failure(s):
            self.unknown_run += 1
            if self.weak_run == 0:
                self.weak_start = t
            self.weak_run += 1
            if self.status in (HEALTHY, RECOVERED) and self.weak_run >= self.confirm + 2:
                self.status = INSUFFICIENT
        else:
            self.unknown_run += 1
        return self.status != before

    def _ok(self, t: int, s: dict, c: str) -> None:
        self.has_baseline = self.has_baseline or bool(s.get("baseline")) or c == OK
        self.unknown_run = self.weak_run = 0
        if self.ok_run == 0:
            self.ok_run_start = t
        self.ok_run += 1
        self.last_ok_t = t
        lat = s.get("latency_ms")
        if c == LATE:
            self.late_run += 1
        else:
            self.late_run = 0
        if c == OK and isinstance(lat, (int, float)):
            res = self.latency.update(float(lat), t)
            self.slow = bool(res["shift"])
        ep = self.episode
        if self.fail_run:
            if ep is not None:
                ep["runs"].append((self.fail_run_start, self.last_fail_t, t))
                if len(ep["runs"]) > MAX_RUNS:
                    first = ep["runs"][0]
                    ep["runs"] = [(first[0], ep["runs"][1][1], ep["runs"][1][2])] + ep["runs"][2:]
                    ep["runs_merged"] = ep.get("runs_merged", 0) + 1
                ep["first_recovery_ms"] = t
            self.fail_run = 0
            self.run_refused = self.run_unanswered = 0
        if ep is None:
            if self.status == INSUFFICIENT:
                self.status = HEALTHY
            elif self.status == RECOVERED and self.last_fail_t is not None and \
                    t - self.last_fail_t >= self.quiet_ms:
                self.status = HEALTHY
            self._slow_status()
            return
        if ep["confirmed_ms"] is not None:
            if self.ok_run >= self.recover and t - self.ok_run_start >= min(self.recover_ms,
                                                                          self.interval * self.recover):
                self._close(t, RECOVERED)
            else:
                self.status = RECOVERING
        else:
            if self.ok_run >= self.recover:
                if ep["peak"] == OBSERVING:
                    self.blips += 1
                    self._close(t, HEALTHY)
                else:
                    self._close(t, RECOVERED)

    def _slow_status(self) -> None:
        if self.status in (HEALTHY, DEGRADED) and self.episode is None:
            self.status = DEGRADED if (self.slow or self.late_run >= 3) else HEALTHY

    def _fail(self, t: int) -> None:
        self.unknown_run = self.weak_run = 0
        self.late_run = 0
        if self.fail_run == 0:
            self.fail_run_start = t
        self.fail_run += 1
        self.ok_run = 0
        self.last_fail_t = t
        ep = self.episode
        if ep is None:
            ep = self.episode = {"last_healthy_ms": self.last_ok_t, "first_failure_ms": t,
                                 "confirmed_ms": None, "first_recovery_ms": None,
                                 "recovered_ms": None, "runs": [], "peak": OBSERVING,
                                 "relapses": 0, "last_failure_ms": t}
        elif self.status == RECOVERING:
            ep["relapses"] += 1
            self.relapses += 1
        ep["last_failure_ms"] = t
        span = t - (self.fail_run_start or t)
        fails = sum(1 for c in self.recent if c == FAIL)
        if self.fail_run >= self.confirm and span >= min(1000, self.interval):
            if ep["confirmed_ms"] is None:
                ep["confirmed_ms"] = t
            self.status = CONFIRMED
            ep["peak"] = CONFIRMED
        elif ep["confirmed_ms"] is not None:
            self.status = CONFIRMED
        elif self.fail_run >= self.warn or fails >= 3:
            self.status = DEGRADED
            if ep["peak"] == OBSERVING:
                ep["peak"] = DEGRADED
        else:
            self.status = OBSERVING

    def _close(self, t: int, status: str) -> None:
        ep = self.episode
        if ep is not None:
            ep["recovered_ms"] = t
            self.last_episode = ep
        self.cut = None
        self.episode = None
        self.status = status
        self.ok_run_start = self.ok_run_start or t

    def _reset_identity(self, t: int) -> None:
        """Adapter generation or recorder session changed: earlier evidence must not carry over.

        Failure runs, recent losses, baseline latency and the open episode are discarded. An
        open episode is kept in self.cut so the incident can end as unresolved, not recovered.
        """
        if self.episode is not None:
            self.cut = dict(self.episode, cut_ms=t)
        self.episode = None
        self.fail_run = self.ok_run = self.weak_run = self.late_run = self.unknown_run = 0
        self.run_refused = self.run_unanswered = 0
        self.fail_run_start = self.ok_run_start = self.weak_start = None
        self.recent.clear()
        self.latency.reset()
        self.slow = False
        self.has_baseline = False
        self.last_ok_t = None
        self.status = HEALTHY
        self.resets += 1

    @property
    def refused_only(self) -> bool:
        """Current failure run contains a refusal: a reply from the destination or a middlebox."""
        return self.fail_run > 0 and self.run_refused > 0

    @property
    def unanswered_down(self) -> bool:
        """Confirmed down with only unanswered failures (no refusal) in the current run."""
        return self.status == CONFIRMED and self.fail_run > 0 and self.run_refused == 0

    def gap(self) -> None:
        """A monitoring gap breaks streak timing; an episode stays open but runs cannot span it."""
        if self.fail_run and self.episode is not None:
            self.episode.setdefault("gaps", 0)
            self.episode["gaps"] += 1
        self.ok_run = 0
        self.ok_run_start = None

    def tick(self, now: int) -> None:
        if self.status == RECOVERED and self.episode is None and self.last_fail_t is not None \
                and now - self.last_fail_t >= self.quiet_ms:
            self.status = HEALTHY

    # ----------------------------------------------------------------- views
    @property
    def failing(self) -> bool:
        return self.status in (CONFIRMED, DEGRADED, OBSERVING) and self.fail_run > 0

    @property
    def down(self) -> bool:
        return self.status == CONFIRMED and self.fail_run > 0

    @property
    def up(self) -> bool:
        return self.ok_run > 0 and self.status not in (CONFIRMED,)

    def stale(self, now: int) -> bool:
        return self.last_t is None or now - self.last_t > max(3 * self.interval, 10_000)

    def snapshot(self) -> dict:
        return {"path": self.path, "kind": self.kind, "target": self.target, "role": self.role,
                "status": self.status, "fail_run": self.fail_run, "ok_run": self.ok_run,
                "last_ok_ms": self.last_ok_t, "last_failure_ms": self.last_fail_t,
                "late": self.late, "blips": self.blips, "relapses": self.relapses,
                "slow": self.slow, "latency": self.latency.to_dict(),
                "episode": dict(self.episode) if self.episode else None}
