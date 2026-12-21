"""Application-owned reporting tasks. One independent local worker per due cycle."""
from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
from pathlib import Path
import shutil
import time

from .alerts import process as notify
from .runtime import Lock, LOG
from .timeutil import DAY, MINUTE, local, midnight, utc_ms
from .writer import FLOOR


@dataclass(frozen=True)
class Job:
    name:str
    start:int
    end:int
    record_id:str|None=None

    @property
    def key(self):
        return f"{self.name}-{self.start}-{self.end}-{self.record_id or 'period'}"


def scheduled(db,now):
    first,last=db.bounds()
    if first is None:
        return
    hour=int(local(now).replace(minute=0,second=0,microsecond=0).timestamp()*1000)
    day=midnight(now)
    previous=midnight(now,-1)
    monday=midnight(now,-local(now).weekday())
    week=midnight(now,-local(now).weekday()-7)
    if first<hour and last>=hour-60*MINUTE:
        yield Job("hourly",hour-60*MINUTE,hour)
    if first<day and last>=previous:
        yield Job("management",previous,day)
        yield Job("technical",previous,day)
    if first<monday and last>=week:
        yield Job("weekly",week,monday)
    for r in db.records("incident",max(0,now-14*DAY),now,limit=400):
        item=r["data"]
        end=item.get("end_ms")
        if not end or end+5*MINUTE>now or end<first:
            continue
        start=max(0,r["ts_ms"]-5*MINUTE)
        yield Job("incident",start,end+5*MINUTE,r["id"])
        if any(token in str(item.get("domain","")).lower() for token in (
                "wan","external","optic","gateway","internet","upstream","forward")):
            yield Job("isp",start,end+5*MINUTE,r["id"])
    for r in db.records("staff",max(0,now-7*DAY),now-5*MINUTE):
        yield Job("staff",r["ts_ms"]-5*MINUTE,r["ts_ms"]+5*MINUTE,r["id"])
    for r in db.records("change",max(0,now-15*DAY),now-DAY):
        at=r["ts_ms"]
        yield Job("intervention",at-7*DAY,at+(7*DAY if at+7*DAY<=now else DAY),r["id"])


def export(db,output,job,fmt,language):
    from .reports import generate
    cfg=db.settings()
    return generate(db,Path(output),job.start,job.end,report=job.name,fmt=fmt,language=language,
                    site=cfg["site"],record_id=job.record_id,
                    trading_hours=(cfg["trading_start"],cfg["trading_end"]))


def process(db):
    root=db.path.parent
    with Lock(root/"reports.lock") as ours:
        if not ours:
            return 0
        now=utc_ms()
        cfg=db.settings()
        info=db.get("jobs",{})
        info.update(checked_ms=now,error="",queued=0)
        try:
            if cfg["remote_enabled"] or cfg["notify_local"] or db.get("alerts",{}).get("enabled"):
                notify(db,now)
        except Exception as exc:
            info["alerts_error"]=type(exc).__name__
        done=[]
        try:
            if cfg["automatic_reports"]:
                if shutil.disk_usage(root).free<FLOOR+128*1024**2:
                    info["error"]="Reports suspended. Low storage."
                else:
                    ledger=db.get("completed_reports",{})
                    ledger={k:t for k,t in ledger.items() if t>now-20*DAY}
                    pending=[(j,lang,j.key+lang) for j in scheduled(db,now) for lang in ("en","bs")
                             if j.key+lang not in ledger]
                    for job,lang,key in pending[:4]:
                        out=root/"reports"/local(job.start).strftime("%Y-%m")
                        if job.record_id:
                            # Directory names never depend on arbitrary input strings.
                            import hashlib
                            out=out/hashlib.sha256(job.record_id.encode()).hexdigest()[:16]
                        path=export(db,out,job,"html" if job.name=="hourly" else "pdf",lang)
                        ts=utc_ms()
                        ledger[key]=ts
                        db.add_record("report",ts,{"path":str(path),"type":job.name,"language":lang,
                                      "start_ms":job.start,"end_ms":job.end})
                        db.set("completed_reports",ledger)
                        done.append(str(path))
                        info["last_ok"]=ts
                    info["queued"]=max(0,len(pending)-len(done))
        except Exception as exc:
            LOG.exception("Scheduled local report failed")
            info["error"]=type(exc).__name__
        info["duration_ms"]=utc_ms()-now
        db.set("jobs",info)
    return 0
