"""Offline scheduler stress test in a separate profile.

Run with python -m tools.profile_runtime. It starts an isolated recorder using
pure Python test adapters. No socket, real hardware or live profile is used.
An optional previously generated 30-day dataset exercises simultaneous export.
"""
from __future__ import annotations

from collections import Counter
import json
import multiprocessing as mp
import os
from pathlib import Path
import statistics
import sys
import threading
import time
import uuid

import psutil

from app.model import Adapter, Result
from app.settings import device
from app.storage import Database
from app.timeutil import DAY, utc_ms

DURATION = 70
GATE = "192.168.100.1"
FIXTURES = [Adapter(p,i,f"fixture-{i}",p,"OFFLINE QA",True,f"192.168.100.{i}",24,GATE,
            (GATE,"8.8.8.8"),1000.0,"PARTIALLY_VERIFIED",
            {"ssid":"TEST ONLY"} if i==12 else {}) for p,i in (("Ethernet",11),("Wi-Fi",12))]
NEVER = threading.Event()


class Fixture:
    def __init__(self):
        self.start=time.perf_counter()

    def discover(self):
        return FIXTURES

    def losses(self):
        return 8 < time.perf_counter()-self.start < 48

    def events(self, since):
        return []

    def counters(self,a):
        return {"rx_bytes":int(time.monotonic()*1024),"speed_mbps":1000}

    def wireless(self,a):
        return {"quality":90,"bssid":"test-radio"}

    def route(self,a,dest,source):
        return {"index":a.index,"source":a.address,"ok":True,"next_hop":GATE,"reason":""}

    def icmp(self,a,*args,timeout):
        failed=self.losses()
        NEVER.wait(timeout if failed else 0.004)
        return Result("TIMEOUT" if failed else "SUCCESS",None if failed else 4.0,
                      "PARTIALLY_VERIFIED",dict(source=a.address,index=a.index))

    def tcp(self,a,*args,timeout):
        route=self.route(a,None,None)
        failed=self.losses()
        NEVER.wait(timeout if failed else 0.012)
        return Result("TIMEOUT" if failed else "SUCCESS",None if failed else 12.0,
                      "VERIFIED",dict(source=a.address,index=a.index,effective_source=a.address,
                      route=route,route_after=route.copy(),binding=dict(ok=True,requested=a.index,
                      observed=a.index),evidence=dict(binding=True,route=True,source=True,route_after=True)))

    dns=https=tcp

    def system_dns(self,*args,timeout):
        failed=self.losses()
        NEVER.wait(timeout if failed else 0.006)
        return Result("TIMEOUT" if failed else "SUCCESS",None if failed else 6.0,"PARTIALLY_VERIFIED")


def recorder(folder):
    from app.monitor import Recorder
    from app.analysis import Engine
    db=Database(folder/"fixture.db")
    net=Fixture()
    Recorder(db,net,net,Engine()).loop(DURATION)


def export_month(folder,doc):
    from app.reports import generate
    from tools.benchmark import START
    start_ms=utc_ms()
    file=generate(Database(doc), folder, START, START+30*DAY, report="technical",
                  site="OFFLINE STRESS TEST", language="en")
    (folder/"export.json").write_text(json.dumps(dict(
        start_ms=start_ms,end_ms=utc_ms(),pdf_bytes=file.stat().st_size)))


def percentile(v, fraction):
    return round(sorted(v)[min(len(v)-1,int(len(v)*fraction))],3) if v else None


def main():
    os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QTimer,Qt
    from app.ui.dashboard import Dashboard
    from app.ui.theme import apply
    from app.ui.common import prepare_fonts
    app=QApplication([])
    apply(app)
    prepare_fonts(app)
    root=Path("qa")/("runtime-"+uuid.uuid4().hex)
    root.mkdir(exist_ok=False,parents=True)
    db=Database(root/"fixture.db").initialize()
    db.settings({"site":"OFFLINE QA ONLY","external":True,"site_confirmed":True,
        "onboarded":True,"automatic_reports":False,"devices":[
            device("Fixture POS","POS","Ethernet","192.168.100.23"),
            device("Fixture printer","Printer","Wi-Fi","192.168.100.24")]})
    p=mp.Process(target=recorder,args=(root,))
    p.start()
    source=Path("qa/synthetic-30d-v2/offline-only.db")
    pdf=mp.Process(target=export_month,args=(root,source)) if source.exists() else None
    child=psutil.Process(p.pid)
    cpu=child.cpu_times()
    child.cpu_percent(None)
    values={k:[] for k in ("ui","rss","threads","cpu","queue","pending","writes","view_ms")}
    w=Dashboard(db,live=False,first_run=False)
    w.resize(1366,768)
    w.show()
    w.poll()
    w.timer.start()
    start=last=time.perf_counter()
    errors=[]
    def on_error(tp,val,tb):
        errors.append(type(val).__name__)
        sys.__excepthook__(tp,val,tb)
    sys.excepthook=on_error
    def interval():
        nonlocal last
        now=time.perf_counter()
        if now-start>2:
            values["ui"].append((now-last)*1000)
        last=now
    pulse=QTimer()
    pulse.setTimerType(Qt.TimerType.PreciseTimer)
    pulse.timeout.connect(interval)
    pulse.start(20)
    views=set()
    def monitor():
        if not p.is_alive():
            app.quit()
            return
        if time.perf_counter()-start>DURATION+30:
            errors.append("timeout")
            app.quit()
            return
        if time.perf_counter()-start>19 and pdf and pdf.pid is None:
            pdf.start()
        try:
            values["rss"].append(child.memory_info().rss)
            values["threads"].append(child.num_threads())
            values["cpu"].append(child.cpu_percent(None))
        except psutil.NoSuchProcess:
            return
        hb=db.get("heartbeat",{})
        if hb.get("status")=="recording":
            for key,value in (("queue",hb["queue"]),("pending",hb["pending"]),("writes",hb["write_ms"])):
                values[key].append(value)
        if w.view and w.view["now_ms"] not in views:
            views.add(w.view["now_ms"])
            values["view_ms"].append(w.view["query_ms"])
    health=QTimer()
    health.timeout.connect(monitor)
    health.start(400)
    app.exec()
    w.closed=True
    w.timer.stop()
    w.pool.waitForDone(8000)
    w.close()
    p.join(10)
    if pdf and pdf.pid:
        pdf.join(80)
    hb=db.get("heartbeat",{})
    data=list(db.iter_samples(0,2**62))
    outcomes=Counter(x["outcome"] for x in data)
    lags=[r["delay_ms"] for r in data if r["kind"] in ("gateway","tcp","dns","https","device")]
    summary=dict(profile="OFFLINE TEST ONLY",duration_s=DURATION,uncaught=errors,observations=len(data),
        recorder_exit=p.exitcode, outcomes=dict(outcomes),lost=hb["lost"],errors=hb["errors"],
        incidents=[i["data"]["type"] for i in db.records("incident")],
        writer_queue_peak=max(values["queue"]),pending_max=max(values["pending"]),
        recorder_threads_peak=max(values["threads"]),cpu_one_core_pct=round(statistics.mean(values["cpu"]),3),
        rss_min=min(values["rss"]),rss_max=max(values["rss"]),rss_last=values["rss"][-1],
        writer_p95_ms=percentile(values["writes"],0.95),lag_p95_ms=percentile(lags,0.95),
        qt_refreshes=len(views),read_p95_ms=percentile(values["view_ms"],0.95),
        qt_timer_period_ms=20,qt_p95_ms=percentile(values["ui"],0.95),qt_p99_ms=percentile(values["ui"],0.99),
        qt_max_ms=percentile(values["ui"],1),qt_ticks=len(values["ui"]),db_integrity=db.check())
    if pdf and pdf.pid:
        report=json.loads((root/"export.json").read_text())
        summary.update(simultaneous_export_s=(report["end_ms"]-report["start_ms"])/1000,
                       recorded_while_exporting=len(db.samples(report["start_ms"],report["end_ms"])))
        assert pdf.exitcode==0 and summary["recorded_while_exporting"]
    s=json.dumps(summary,indent=2)
    (root/"result.json").write_text(s,encoding="utf-8")
    print(root,s)
    assert not errors and not p.exitcode and hb["status"]=="stopped"
    assert hb["lost"]==0 and db.check()=="ok" and outcomes["TIMEOUT"]>50
    assert len(views)>DURATION//3 and max(values["pending"])<=32 and max(values["queue"])<=64


if __name__=="__main__":
    mp.freeze_support()
    main()
