"""Incident correlation and read-only replay. Only completed observations are visible."""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict

from .history import current_paths, device_status, latest_by_target, range_data
from .model import UNKNOWN
from .timeutil import MINUTE, stamp, duration, utc_ms


def timing(item):
    return {
        "Last healthy":item.get("last_healthy_ms") or item.get("last_known_healthy_ms"),
        "First failure":item.get("first_failure_ms") or item.get("first_failed_ms") or item.get("start_ms"),
        "First recovery":item.get("first_recovery_ms") or item.get("recovery_ms"),
        "Confirmed recovery":item.get("confirmed_recovery_ms") or
                              (item.get("end_ms") if item.get("status")=="RECOVERED" else None),
    }


def equipment_links(db, start, end):
    """A delta is localized to a reading interval, not to the time it was pasted."""
    messages=[]
    before=db.records("switch",0,start,limit=1)
    records=list(reversed(db.records("switch",start,end+24*60*MINUTE,limit=250)))
    prev=before[0]["ts_ms"] if before else None
    for record in records:
        at=record["ts_ms"]
        data=record["data"]
        if prev is not None and prev<=end and at>=start:
            for p in data.get("ports",[]):
                if (p.get("error_delta") or 0)>0:
                    check={1:"25 m uplink, Huawei LAN2 and both connectors",
                           2:"POS patch lead and adapter",
                           3:"monitoring dock and patch lead"}.get(p.get("port"),"port assignment")
                    messages.append(f"Port {p['port']} added {p['error_delta']} bad packets between "
                        f"{stamp(prev)} and {stamp(at)}. The interval overlaps the incident. "
                        f"Check the {check}. Exact error times and cause are unknown.")
        prev=at
        if at>end:
            break
    for record in db.records("router",start-60_000,end+60_000,limit=20):
        data=record["data"]
        if data.get("los") is True:
            messages.append(f"Optical loss was recorded at {stamp(record['ts_ms'])}. Confirm its duration with the provider.")
        elif data.get("wan"):
            messages.append(f"WAN state reported as {str(data['wan'])[:40]} at {stamp(record['ts_ms'])}.")
    return messages


def waterfall(samples):
    """Compute first failed and first later successful samples with no interpolation."""
    out={}
    for r in samples:
        if r["kind"] not in ("gateway","device","tcp","internet","dns","https","system_dns","service"):
            continue
        key=(r["path"],r["kind"],r["target"])
        d=out.setdefault(key,{"key":key,"healthy":None,"failure":None,"recovery":None,
                              "worst":None,"peak":None,"missing":0,"failed":0,"ok":0})
        t=r["finished_ms"]
        if (r["outcome"] in UNKNOWN or not r["baseline"] or
                (r["kind"] in ("tcp","dns","https","internet","service")
                 and r["verification"] != "VERIFIED")):
            d["missing"]+=1
        elif r["outcome"] in ("SUCCESS", "LATE_RESPONSE"):
            d["ok"]+=1
            if d["failure"] is None:
                d["healthy"]=t
            elif d["recovery"] is None:
                d["recovery"]=t
            if r["latency_ms"] is not None and (d["peak"] is None or r["latency_ms"]>d["peak"]):
                d["peak"],d["worst"]=r["latency_ms"],t
        else:
            d["failed"]+=1
            if d["failure"] is None:
                d["failure"]=t
    return sorted(out.values(),key=lambda d:(d["failure"] or 2**62,d["key"]))


def narrative(item):
    if "data" in item:
        return f'{item["data"].get("type","Report")} was logged for {stamp(item["ts_ms"])}. The timeline shows the surrounding recorded checks.'
    paths=", ".join(item.get("paths",[])) or "scope unconfirmed"
    times=timing(item)
    start=times["First failure"]
    s=f'{item["title"]} · {paths}. The first indication was at {stamp(start)}.'
    if times["Last healthy"]:
        s+=f' The previous healthy observation was at {stamp(times["Last healthy"])}.'
    if item.get("domain") in ("monitoring","power"):
        s+=" This is a gap in monitoring evidence. Restaurant downtime is unknown."
        if times["Confirmed recovery"]:
            s+=f' Recording resumed by {stamp(times["Confirmed recovery"])}.'
        return s
    if times["First recovery"]:
        s+=f' The first sign of recovery was at {stamp(times["First recovery"])}.'
    if times["Confirmed recovery"]:
        s+=f' Recovery was confirmed at {stamp(times["Confirmed recovery"])}.'
    elif item.get("interrupted"):
        s+=" Recording was interrupted. Recovery is unknown."
    else:
        s+=" Recovery has not been confirmed by this record."
    return s


def markers(db):
    items=db.records("staff",limit=120)+db.records("change",limit=80)
    items.extend(r["data"] for r in db.records("incident",limit=300))
    return sorted(items,key=lambda r:r.get("ts_ms",r.get("start_ms",0)),reverse=True)


class Replay:
    """A window contains at most 30 min of raw rows. Longer incidents use pages."""
    def __init__(self,db,item,focus=None):
        self.item=item
        now=utc_ms()
        at=item.get("ts_ms") or item.get("start_ms")
        end=item.get("end_ms") or (at if "ts_ms" in item else now)
        self.anchor=at
        self.overall=(at-5*MINUTE,min(end+5*MINUTE,now))
        self.start=max(self.overall[0],(focus or at)-5*MINUTE)
        self.end=min(self.overall[1],self.start+30*MINUTE)
        self.summary=narrative(item)
        self.links=equipment_links(db,at,end)
        self.history=range_data(db,self.start,self.end+1)
        samples=list(db.iter_samples(self.start,self.end+1))
        self.rows=sorted((r for r in samples if r["finished_ms"]<=self.end),key=lambda r:r["finished_ms"])
        self.finished=[r["finished_ms"] for r in self.rows]
        self.waterfall=waterfall(self.rows)
        self.staff=db.records("staff",self.start,self.end+1)
        self.changes=db.records("change",self.start,self.end+1)
        self.events=db.records("event",self.start,self.end+1)
        self.incidents=[r["data"] for r in db.records("incident",0,self.end+1)
                        if (r["data"].get("end_ms") or now)>=self.start]
        self.hardware={k:db.records(k,0,self.end+1) for k in ("switch","router")}
        self.jump=timing(item) if "data" not in item else {}
        self.jump["Staff report"]=self.staff[-1]["ts_ms"] if self.staff else None
        if "ts_ms" in item:
            self.jump["Report or change"]=item["ts_ms"]
        bad=defaultdict(int)
        for s in self.rows:
            if s["kind"] in ("gateway","tcp","dns","https","device") and s["baseline"] and s["outcome"] not in UNKNOWN|{"SUCCESS"}:
                bad[s["finished_ms"]//1000]+=1
        if bad:
            t=max(bad,key=bad.get)
            self.jump["Most failures"]=next(s["finished_ms"] for s in self.rows if s["finished_ms"]//1000==t)
        worst=max((s for s in self.rows if s["latency_ms"] is not None),key=lambda s:s["latency_ms"],default=None)
        self.jump["Slowest reply"]=worst["finished_ms"] if worst else None

    def frame(self,ms,cfg):
        ms=max(self.start,min(self.end,ms))
        idx=bisect_right(self.finished,ms)
        first=bisect_right(self.finished,ms-90_000)
        latest=latest_by_target(self.rows[first:idx],ms)
        paths=current_paths(latest,ms,self.history,True)
        for p in paths.values():
            # The chart displays the whole window. Its aggregate must never masquerade
            # as a measurement at the playback cursor.
            p["history"] = [point for point in p.get("history",[]) if point[0] <= ms]
            for name in ("coverage","availability","loss","observed_ms","unknown_ms","down_ms"):
                p.pop(name,None)
        # Confirmation of deployment today does not establish a historical cable.
        return dict(now_ms=ms,latest=latest,paths=paths,settings={**cfg,"confirmed_links":[]},
            devices=device_status(cfg["devices"],latest,ms,True,paths),
            onsite=any(p.get("up") and p.get("site") for p in paths.values()),
            staff=[r for r in self.staff if r["ts_ms"]<=ms],
            changes=[r for r in self.changes if r["ts_ms"]<=ms],
            events=[r for r in self.events if r["ts_ms"]<=ms],
            **{k:[r for r in items if r["ts_ms"]<=ms] for k,items in self.hardware.items()})
