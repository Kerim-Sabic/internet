"""Offline 30-day end-to-end storage load. No sockets or production paths.

Run from the repository with python -m tools.benchmark --days 30.
The dataset is deliberately retained under qa for replay/performance checks.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import shutil
import sys
import time
from pathlib import Path

import psutil

from app.model import Sample, PATHS
from app.storage import Database, merge_rollups, VERSION
from app.timeutil import DAY, MINUTE

START = int(dt.datetime(2026,9,30,tzinfo=dt.timezone.utc).timestamp()*1000)
LABEL = "OFFLINE TEST ONLY"
DESTS = ("192.0.2.21","192.0.2.22","192.0.2.23")


def generate(i, rand):
    """30 daily missing intervals, 5-minute external failure every fifth day."""
    t = START+i*MINUTE
    if i % 1440 == 351:
        return []
    outage = i % 7200 in range(878,883)
    rows = []
    for index,path in enumerate(PATHS,1):
        ip = f"192.0.2.{index+2}"
        common = {"source":ip,"index":index,"guid":"fixture-"+str(index),"site":True,
                  "session":"SYNTHETIC-TEST-ONLY","requested_index":index,"requested_source":ip,
                  "site_state":"PARTIALLY_VERIFIED"}
        route = {"ok":True, "source":ip,"index":index,"next_hop":"192.0.2.1","reason":""}
        for sec in range(60):
            at = t+sec*1000
            def add(kind,target,interval,offset,details=None,failed=False,verified=True):
                latency = round(rand.uniform(4.0,28.0),3)
                if kind in ("link","counters","wifi","health"):
                    latency = None
                ms = at+offset
                delay = rand.randrange(0,8)
                elapsed = 1300 if failed else round((latency or 0.2)+rand.uniform(0.1,1.5),3)
                rows.append(Sample(ms,ms+delay,ms+delay+round(elapsed),elapsed,delay,path,
                    kind,target,"TIMEOUT" if failed else "SUCCESS",
                    "VERIFIED" if verified else "PARTIALLY_VERIFIED",
                    None if failed else latency,{**common,**(details or {})},interval*1000,1,True).to_dict())
            add("link",path,1,0,{"name":LABEL,"up":True,"address":ip,"gateway":"192.0.2.1",
                "speed_mbps":1000,"description":"Synthetic adapter","prefix":24},verified=False)
            add("gateway","192.0.2.1",1,0,{"route":route},verified=False)
            if sec%2==0:
                for k,dest in enumerate(DESTS):
                    add("tcp",dest,2,50+150*k,{"route":route,"route_after":route,"family":4,
                        "destination":dest,"binding":True,"port":443,"epoch_ms":at},outage)
                add("internet","multi",2,0,{"derived":True,"successes":[] if outage else DESTS,
                    "failures":DESTS if outage else []},outage)
            if sec%5==0:
                for k,dest in enumerate(("192.0.2.1",*DESTS[:2])):
                    add("dns",dest,5,160+k*80,{"roles":[("gateway","google","cloudflare")[k]],
                        "domain":"example.test","rcode":0,"answers":["198.51.100.8"],"qtype":"A",
                        "route":route,"route_after":route,"ttl":120},outage)
                for k,role in enumerate(("POS","Printer")):
                    add("device","fixture-"+role,5,120+45*k,{"role":role},verified=False)
                if path=="Wi-Fi":
                    add("wifi","association",5,120,{"quality":rand.randint(61,97),"ssid":"Test lab",
                        "bssid":"synthetic-ap","rx_mbps":400,"tx_mbps":400},verified=False)
            if sec%10==0:
                add("counters",path,10,50,{"rx_bytes":at*45,"tx_bytes":at*4,
                    "rx_mbps":rand.random()*3,"tx_mbps":rand.random(),"rx_errors":0,
                    "tx_errors":0},verified=False)
            for k,provider in enumerate(("Test A","Test B")):
                if sec%15==1+k*5:
                    add("https",provider,15,340,{"status":204,"dns_ms":8,"tcp_ms":21,
                        "tls_ms":22,"ttfb_ms":34,"certificate":True,"route":route},outage)
    rows.sort(key=lambda r:r["requested_ms"])
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=30, choices=range(1,32))
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    base = Path(__file__).resolve().parents[1]/"qa"/f"synthetic-{args.days}d-v{VERSION}"
    base.mkdir(exist_ok=True,parents=True)
    dest = base/"offline-only.db"
    if dest.exists() and not args.resume:
        raise SystemExit("Test dataset already exists. Use --resume to continue or recheck it.")
    if shutil.disk_usage(base).free < 3_500_000_000:
        raise SystemExit("Reserve 3.5 GB of free space before running this optional test.")
    db = Database(dest).initialize()
    db.set("fixture",LABEL)
    proc = psutil.Process()
    start = time.monotonic()
    cpu = time.process_time()
    peak = 0
    minutes = 1440 * args.days
    start_at = db.get("through",0)
    with db.transaction(True) as conn:
        n = conn.execute("SELECT COALESCE(sum(n),0) FROM minutes").fetchone()[0]
    stats = dict(label=LABEL,days=args.days,minutes=minutes,started_at_minute=start_at)
    for i in range(start_at,minutes,30):
        if shutil.disk_usage(base).free < 1_000_000_000:
            raise SystemExit("Free space guard reached. No further test data will be written.")
        with db.transaction() as conn:
            for j in range(i,min(minutes,i+30)):
                rows = generate(j,random.Random(1200+j))
                db.put_minute(conn,START+j*MINUTE,rows)
                n += len(rows)
        db.set("through",i+30)
        peak = max(peak,proc.memory_info().rss)
        if (i+30) % 720 == 0:
            print("minutes",i+30,"rows",n,"seconds",round(time.monotonic()-start,1),
                  "MB",round(db.size()/1e6,1),flush=True)
    stats.update(samples=n,build_seconds=round(time.monotonic()-start,3),
        cpu_seconds=round(time.process_time()-cpu,3),peak_rss=peak,db_bytes=db.size(),
        database_growth_bytes_per_day=round(db.size()/args.days))
    end = START+DAY*args.days
    tick = time.monotonic()
    roll = merge_rollups(db.rollups(START,end))
    stats["aggregate_seconds"]=round(time.monotonic()-tick,3)
    stats["rollup_rows"]=sum(r["n"] for r in roll)
    assert stats["rollup_rows"]==n
    assert all(r["observed_ms"]==DAY*args.days-MINUTE*args.days for r in roll if r["kind"]=="internet")
    tick = time.monotonic()
    raw = db.samples(end-MINUTE*5,end)
    stats["five_minute_query_ms"]=round((time.monotonic()-tick)*1000,3)
    stats["five_minute_count"]=len(raw)
    stats["integrity"]=db.check()
    (base/"performance.json").write_text(json.dumps(stats,indent=2),encoding="utf-8")
    print(json.dumps(stats),flush=True)


if __name__=="__main__":
    main()
