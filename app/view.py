"""Local read-only composition. Called by one background worker, never on the UI thread."""
from __future__ import annotations

import platform
import time
from pathlib import Path

import psutil

from .history import aligned_paths, current_paths, device_status, diagnose, latest_by_target, range_data
from .model import PATHS
from .policy import ACTIVE_STATES
from .timeutil import utc_ms, MINUTE


def recent(db, now):
    return db.samples(now-90_000,now+1,limit=4800)


def inspect_system(root):
    old = []
    base = Path.home() / "Documents"
    for sub in ("RestaurantWatch-Live","Codex/2026-12-16/new-chat-2"):
        p = base/sub
        if p.is_dir():
            old.append(str(p))
    battery = psutil.sensors_battery()
    return dict(os=platform.platform(),power=("AC" if battery and battery.power_plugged else
                "Battery" if battery else "No battery reported"),
                battery=battery.percent if battery else None,
                legacy=old, root=str(root))


def context(db, ms, window_ms=300_000):
    start,end=ms-window_ms,ms+window_ms
    rows = list(db.iter_samples(start,end+1))
    groups = {}
    for row in rows:
        if row["kind"] not in ("gateway","tcp","dns","https","device","gap","internet","link"):
            continue
        key = row["path"],row["kind"],row["target"]
        d = groups.setdefault(key,dict(total=0,passed=0,failed=0,unknown=0,first_bad=None,
                                       first_ok_after=None, last=None,peak=None))
        d["total"]+=1
        d["last"]=row["requested_ms"]
        if row["outcome"]=="SUCCESS":
            d["passed"]+=1
            v = row["latency_ms"]
            if v is not None:
                d["peak"]=max(d["peak"] or 0,v)
            if d["first_bad"] and not d["first_ok_after"]:
                d["first_ok_after"]=row["requested_ms"]
        elif row["baseline"] and row["outcome"] in ("TIMEOUT","NETWORK_UNREACHABLE",
                 "HOST_UNREACHABLE","TLS_FAILURE","DNS_FAILURE","UNEXPECTED_RESPONSE","CONNECTION_REFUSED"):
            d["failed"]+=1
            if not d["first_bad"]:
                d["first_bad"]=row["requested_ms"]
        else:
            d["unknown"]+=1
    return groups


class ViewBuilder:
    def __init__(self, db):
        self.db = db
        self.system = inspect_system(db.path.parent)
        self.cache = self.cached_key = None

    def fetch(self, seconds=900, fixed=None, now=None):
        start_time = time.monotonic()
        now = now or utc_ms()
        db = self.db
        cfg = db.settings()
        health = db.health()
        hb = health["heartbeat"]
        active = (hb.get("status")=="recording" and -1000 <= now-hb.get("time_ms",0)<=6000)
        rows = recent(db,now)
        if fixed:
            start,end = fixed
            key = tuple(fixed)
        else:
            start,end = now-int(seconds*1000),now
            # Long views are immutable between closed time buckets. Live status remains current.
            step = 2 if seconds<=300 else 5 if seconds<=1800 else max(20,min(600,seconds//240))
            key = ("live",seconds,now//(1000*step))
        if key!=self.cached_key:
            self.cache = range_data(db,start,end)
            self.cached_key=key
        data = self.cache
        latest = latest_by_target(rows,now)
        paths = current_paths(latest,now,data,active)
        matching = [p for p in paths.values() if p.get("up") and p.get("state") in ACTIVE_STATES]
        hardware = {k:db.records(k,limit=500) for k in ("switch","router")}
        for k in ("staff","change","event"):
            hardware[{"change":"changes","event":"events"}.get(k,k)]=db.records(k,limit=500)
        view = dict(**data, **hardware, now_ms=now, recording=active, settings=cfg, mode=cfg["mode"],
                    seconds=seconds, paused=False, db_ok=hb.get("status")!="low_storage",
                    session_ms=max(0,now-hb.get("started_ms",now)) if active else 0,
                    raw=rows, latest=latest, paths=paths, system=self.system,
                    devices=device_status(cfg["devices"],latest,now,active,paths), health=health,
                    show=db.get("show",0),desired=db.get("desired",True),restarts=db.get("restarts",0),
                    jobs=db.get("jobs",{}), support=db.get("support",[]),
                    reports=db.records("report",limit=100), alerts=db.get("alerts",{}),
                    approvals=db.get("alert_approvals",{}),toast=db.get("toast",{}),
                    incidents=[r["data"] for r in db.records("incident",limit=500)],
                    onsite=bool(matching) and cfg["site_confirmed"],
                    dual=bool(cfg["site_confirmed"] and cfg["external"] and
                              len(matching)==2 and aligned_paths(paths,rows,now)))
        view["summary"]=diagnose(view)
        view["query_ms"]=round((time.monotonic()-start_time)*1000,1)
        return view
