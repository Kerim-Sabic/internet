"""Qt composition root. Presentation and analysis work never owns the recorder."""
from __future__ import annotations

import csv
import json
import logging
import os
import sys
import uuid
from pathlib import Path

from PySide6.QtCore import (QObject, QRunnable, QThreadPool, QTimer, Signal, Qt,
                           QSettings, QEvent)
from PySide6.QtGui import QAction, QCloseEvent
from PySide6.QtWidgets import (QApplication, QFileDialog, QHBoxLayout, QLabel, QMenu, QMessageBox,
                               QSystemTrayIcon, QWidget, QToolTip)

from app import runtime, alerts
from app.jobs import Job,export
from app.settings import validate
from app.storage import Database
from app.timeutil import utc_ms, midnight,DAY, MINUTE
from app.view import ViewBuilder
from app.ui.brand import icon
from app.ui.common import prepare_fonts,show_details,copy
from app.ui.shell import Shell,PAGES
from app.ui.overview import OverviewPage
from app.ui.topology import TopologyPage
from app.ui.charts import ChartPanel
from app.ui.network import PathPage, DNSPage, VerificationPage, RawPage
from app.ui.system import SettingsPage, Setup, channel_setup, ask
from app.ui.health import HealthPage
from app.ui.incidents import IncidentPage,ReplayPage
from app.ui.reports import ReportPage,export_dialog
from app.ui.business import DevicePage,LogPage,problem
from app.ui.equipment_pages import RouterPage,SwitchPage
from app.ui.theme import apply


class Sink(QObject):
    completed=Signal(str,object,object)


class Work(QRunnable):
    def __init__(self,fn,sink,token):
        super().__init__()
        self.fn,self.sink,self.token=fn,sink,token

    def run(self):
        result,error=None,None
        try:
            result=self.fn()
        except Exception as exc:
            runtime.LOG.exception("Background task failed")
            error=exc
        try:
            self.sink.completed.emit(self.token,result,error)
        except RuntimeError:
            pass


def write_raw(db,rows):
    path=db.path.parent/"exports"/("private-observations-"+str(utc_ms())+".csv")
    path.parent.mkdir(exist_ok=True,parents=True)
    def safe(v):
        if isinstance(v,(list,dict)):
            v=json.dumps(v,ensure_ascii=False)
        if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")):
            return "'"+v
        return v
    with path.open("x",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0].keys()))
        w.writeheader()
        for row in rows:
            w.writerow({k:safe(v) for k,v in row.items()})
    return path


def page_factories():
    def AnalyticsPage(action):
        from app.ui.analytics import AnalyticsPage as Analytics
        return Analytics(action)
    def ReliabilityPage(action):
        from app.ui.analytics import ReliabilityPage as Reliability
        return Reliability(action)
    return {"overview":OverviewPage,"topology":TopologyPage,"incidents":IncidentPage,"replay":ReplayPage,
        "ethernet":lambda a:PathPage(a,"Ethernet"),"wifi":lambda a:PathPage(a,"Wi-Fi"),
        "switch":SwitchPage,"router":RouterPage,"dns":DNSPage,"devices":DevicePage,
        "operations":lambda a:DevicePage(a,True),"staff":LogPage,"changes":lambda a:LogPage(a,True),
        "analytics":AnalyticsPage,"reliability":ReliabilityPage,"reports":ReportPage,
        "health":HealthPage,"settings":SettingsPage,"verification":VerificationPage,"raw":RawPage}


class Dashboard(Shell):
    def __init__(self,db,*,live=True,first_run=True,factories=None):
        self.db=db
        self.live=live
        self.first_run=first_run
        self.closed=False
        self.paused=False
        self.fixed=None
        self.sequence=0
        self.seconds=db.settings()["seconds"]
        self.show_id=db.get("show",0)
        self.last_notice=utc_ms()
        self.setup=None
        self.running=False
        self.needs_refresh=False
        self.builder=ViewBuilder(db)
        self.callbacks={}
        self.tray=None
        self.issue=None
        self.failing=False
        self.factories=factories or page_factories()
        super().__init__(self.dispatch)
        self.setWindowIcon(icon())
        self.setWindowTitle("VERA NOC   ·   Network Intelligence")
        self.pool=QThreadPool(self)
        self.pool.setMaxThreadCount(3)
        self.sink=Sink(self)
        self.sink.completed.connect(self.finished)
        self.ensure("overview")
        self.navigate("overview")
        self.status=QLabel(self)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setStyleSheet("background:#192331;color:#F2F5FA;border:1px solid #354156;"
                                  "border-radius:6px;padding:10px 14px;")
        self.status.hide()
        self.notice_timer=QTimer(self)
        self.notice_timer.setSingleShot(True)
        self.notice_timer.timeout.connect(self.status.hide)
        if live and QSystemTrayIcon.isSystemTrayAvailable():
            self.make_tray()
        self.timer=QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.poll)
        if live:
            self.timer.start()
            self.poll()

    def ensure(self,key):
        if key in self.pages:
            return
        child=self.factories[key](self.dispatch)
        if key=="overview":
            chart=ChartPanel(self.dispatch)
            chart.setMinimumHeight(565)
            child.set_chart(chart)
        self.set_page(key,child)

    def make_tray(self):
        self.tray=QSystemTrayIcon(self.windowIcon(),self)
        self.tray.setToolTip("VERA NOC · Network Intelligence")
        menu=QMenu(self)
        for title,fn in (("Open dashboard",self.open_window),
                         ("Start recording",lambda:self.dispatch("start",{})),
                         ("Stop recording",lambda:self.dispatch("stop",{})),
                         ("Pause / resume visual updates",lambda:self.dispatch("pause",{})),
                         ("Export report…",self.tray_export),
                         ("Report a problem…",lambda:self.dispatch("report",{})),
                         ("Exit completely",lambda:self.dispatch("quit",{}))):
            menu.addAction(title).triggered.connect(fn)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason:self.open_window() if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,QSystemTrayIcon.ActivationReason.DoubleClick) else None)
        self.tray.show()

    def tray_export(self):
        self.open_window()
        self.dispatch("export",{})

    def open_window(self):
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()
        self.poll()

    def closeEvent(self,event:QCloseEvent):
        if self.closed or not self.live:
            event.accept()
        elif self.tray is not None:
            event.ignore()
            self.hide()
        else:
            # On a shell without a tray keep a path back to the controls.
            event.ignore()
            self.showMinimized()

    def notice(self,message):
        self.status.setText(str(message)[:110])
        self.status.adjustSize()
        self.status.move(max(12,self.width()-self.status.width()-28),self.height()-self.status.height()-24)
        self.status.show()
        self.status.raise_()
        self.notice_timer.start(4500)

    def submit(self,fn,done=None,fail=None):
        if self.closed:
            return False
        if len(self.callbacks)>=10:
            self.notice("Please let the active tasks finish.")
            return False
        key=uuid.uuid4().hex
        self.callbacks[key]=(done,fail)
        self.pool.start(Work(fn,self.sink,key))
        return True

    def finished(self,key,result,exc):
        done,fail=self.callbacks.pop(key,(None,None))
        if self.closed:
            return
        try:
            if exc is not None:
                if fail:
                    fail(exc)
                else:
                    self.error(exc)
            elif done:
                done(result)
        except Exception as error:
            runtime.LOG.exception("Display callback failed")
            self.error(error)

    def error(self,error):
        if self.failing or self.closed:
            return
        self.failing=True
        try:
            QMessageBox.warning(self,"VERA NOC",str(error)[:650] or type(error).__name__)
        finally:
            self.failing=False

    def poll(self):
        if self.closed:
            return
        if self.running:
            self.needs_refresh=True
            return
        self.needs_refresh=False
        token=self.sequence
        seconds,fixed=self.seconds,self.fixed
        def display(v):
            self.running=False
            if token==self.sequence:
                self.accept(v)
            else:
                self.needs_refresh=True
            if self.needs_refresh:
                QTimer.singleShot(50,self.poll)
        def fail(exc):
            self.running=False
            self.notice("Reading failed · "+type(exc).__name__+" · retrying")
        if not self.isVisible() and self.view:
            def hidden(item):
                self.running=False
                self.check_signals(item)
            self.running=self.submit(lambda:{"show":self.db.get("show",0),"toast":self.db.get("toast",{})},hidden,fail)
        else:
            self.running=self.submit(lambda:self.builder.fetch(seconds,fixed),display,fail)

    def check_signals(self,v):
        if v.get("show",0)>self.show_id:
            self.show_id=v["show"]
            self.open_window()
        n=v.get("toast",{})
        if self.tray and n.get("ts",0)>self.last_notice:
            self.last_notice=n["ts"]
            self.tray.showMessage("VERA NOC",alerts.TEMPLATES.get(n["type"],"Review local monitoring."))

    def accept(self,v):
        self.check_signals(v)
        if self.paused and self.view:
            self.view.update(paused=True,recording=v["recording"],session_ms=v["session_ms"])
            self._update_chrome()
            return
        v["paused"]=self.paused
        self.refresh(v)
        if self.tray:
            self.tray.setToolTip("VERA NOC · "+v["summary"]["headline"])
        if self.setup is not None and self.setup.isVisible():
            self.setup.refresh(v)
        if self.first_run:
            self.first_run=False
            if not v["settings"]["onboarded"] and self.isVisible():
                QTimer.singleShot(200,self.open_setup)

    def open_setup(self):
        if not self.view:
            return
        if self.setup is None:
            self.setup=Setup(self,self.dispatch,self.view)
        self.setup.refresh(self.view)
        self.setup.show()
        self.setup.raise_()

    def save_settings(self,mods):
        before=self.db.settings()
        validated=validate({**before,**mods})
        if before["startup"]!=validated["startup"]:
            runtime.startup(validated["startup"])
        try:
            cfg=self.db.settings(mods)
        except Exception:
            if before["startup"]!=validated["startup"]:
                runtime.startup(before["startup"])
            raise
        if self.view:
            self.view.update(settings=cfg,mode=cfg["mode"])
            self.refresh(self.view)
        self.notice("Settings saved locally")
        self.poll()

    def dispatch(self,name,payload):
        try:
            self.route_action(name,payload or {})
        except Exception as exc:
            runtime.LOG.exception("Action failed: %s",name)
            self.error(exc)

    def route_action(self,name,d):
        if name=="navigate":
            self.status.hide()
            k=d["page"]
            self.ensure(k)
            self.navigate(k)
            if k=="settings" and self.view:
                self.pages[k].reload()
        elif name=="range":
            if "start_ms" in d and "end_ms" in d:
                a,b=int(d["start_ms"]),int(d["end_ms"])
                if a>=b or b-a>366*DAY:
                    raise ValueError("Choose a positive interval of up to a year.")
                self.fixed=(a,b)
                self.seconds=(b-a)//1000
            else:
                self.fixed=None
                self.seconds=d["seconds"]
                self.db.settings({"seconds":self.seconds})
            self.sequence+=1
            self.paused=False
            self.notice("Loading selected interval…")
            self.poll()
        elif name=="work":
            if d.get("label"):
                self.notice(d["label"])
            def complete(output):
                if d.get("label") == self.status.text():
                    self.status.hide()
                if d.get("then"):
                    d["then"](output)
            self.submit(lambda:d["fn"](self.db), complete, d.get("fail"))
        elif name=="settings":
            self.save_settings(d)
        elif name=="mode":
            self.save_settings({"mode":d["mode"]})
            if d["mode"]=="manager":
                self.dispatch("navigate",{"page":"overview"})
        elif name=="replay":
            self.dispatch("navigate",{"page":"replay"})
            self.pages["replay"].choose(d.get("id"))
        elif name=="report":
            problem(self,self.dispatch)
        elif name=="record":
            rid=self.db.add_record(d["kind"],d["ts_ms"],d["data"],record_id=d.get("record_id"))
            self.notice("Saved · "+str(d["data"].get("type","Recorded observation")))
            self.poll()
        elif name=="pause":
            self.paused=not self.paused
            if self.view:
                self.view["paused"]=self.paused
                self._update_chrome()
            self.notice("Display paused · recording is independent" if self.paused else "Live updates resumed")
            self.poll()
        elif name=="start":
            runtime.start(self.db)
            self.paused=False
            self.notice("Starting recorder")
            self.poll()
        elif name=="stop":
            runtime.stop(self.db)
            self.notice("Stopping after pending checks complete")
            self.poll()
        elif name=="quit":
            self.closed=True
            self.timer.stop()
            self.db.set("next_launch_start", self.db.get("desired",True))
            runtime.stop(self.db)
            if self.tray:
                self.tray.hide()
            self.close()
            QApplication.quit()
        elif name=="setup":
            self.open_setup()
        elif name=="channel":
            channel_setup(self,self.dispatch,d["name"],self.view)
        elif name=="approve":
            approved=self.db.get("alert_approvals",{})
            if d["values"] is not None:
                alerts.save_channel(self.db.path.parent,d["name"],d["values"])
                approved[d["name"]]=utc_ms()
            else:
                approved.pop(d["name"],None)
            self.db.set("alert_approvals",approved)
            self.notice("Destination authorization updated")
            self.poll()
        elif name=="export" and self.view:
            export_dialog(self,self.dispatch,self.view,d)
        elif name=="today":
            now=utc_ms()
            self.dispatch("generate",{"start_ms":midnight(now),"end_ms":now,
                "report":"management","fmt":"pdf","language":self.db.settings()["language"]})
        elif name=="generate":
            self.notice("Preparing local report…")
            job=Job(d["report"],d["start_ms"],d["end_ms"],d.get("record_id"))
            def generate():
                out=self.db.path.parent/"exports"/(str(utc_ms())+"-"+uuid.uuid4().hex[:6])
                path=export(self.db,out,job,d["fmt"],d["language"])
                self.db.add_record("report",utc_ms(),{"type":job.name,"path":str(path),
                    "language":d["language"],"start_ms":job.start,"end_ms":job.end})
                return path
            self.submit(generate,self.saved)
        elif name=="csv":
            if not d["rows"]:
                self.notice("No matching rows to export.")
            elif ask(self,"Private export","Save these raw observations locally? The file includes device and interface identifiers."):
                self.submit(lambda:write_raw(self.db,d["rows"]),self.saved)
        elif name=="legacy":
            self.legacy(d)
        elif name=="diagnostics":
            from app.support import self_test
            self.dispatch("navigate",{"page":"health"})
            self.notice("Running isolated checks…")
            def finished(rows):
                self.db.set("support",rows)
                self.notice(f'{sum(r["ok"] for r in rows)} of {len(rows)} self-tests passed')
                self.poll()
            self.submit(self_test,finished)
        elif name=="integrity":
            self.notice("Checking database integrity…")
            self.submit(self.db.check,lambda msg:show_details(self,"Database integrity",msg))
        elif name=="backup":
            dest=self.db.path.parent/"backups"/f"vera-{utc_ms()}.sqlite3"
            self.notice("Creating a private backup…")
            self.submit(lambda:self.db.backup(dest),self.saved)
        elif name=="restore":
            selected,_=QFileDialog.getOpenFileName(self,"Select a VERA backup","","SQLite backup (*.sqlite3 *.db)")
            if selected:
                dest=self.db.path.parent/"restored"/str(utc_ms())/"vera.sqlite3"
                self.submit(lambda:Database.restore(Path(selected),dest),self.saved)

    def saved(self,path):
        self.poll()
        show_details(self,"Saved locally",str(path))

    def legacy(self,d):
        from app.legacy import import_recordings,summary
        dest=self.db.path.parent/"legacy-wireless.sqlite3"
        if d.get("summary"):
            fn=lambda:summary(dest)
        else:
            selected=(QFileDialog.getExistingDirectory(self,"RestaurantWatch folder") if d["directory"] else
                      QFileDialog.getOpenFileName(self,"Historical CSV","","CSV (*.csv)")[0])
            if not selected:
                return
            fn=lambda:import_recordings(Path(selected),dest)
        self.notice("Reading separate historical evidence…")
        self.submit(fn,lambda rows:show_details(self,"LEGACY — WIRELESS MEASUREMENTS",rows))


def launch(db,tray=False):
    if os.name=="nt":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(runtime.APP_ID)
    app=QApplication([sys.argv[0]])
    app.setApplicationName("VERA NOC")
    app.setQuitOnLastWindowClosed(False)
    prepare_fonts(app)
    apply(app)
    app.setWindowIcon(icon())
    db.set("jobs_ready",True)
    if db.get("desired",True) or db.get("next_launch_start",False):
        runtime.start(db)
    db.set("next_launch_start",False)
    window=Dashboard(db)
    rect=app.primaryScreen().availableGeometry()
    window.resize(min(1610,rect.width()-36),min(960,rect.height()-48))
    window.move(rect.center()-window.rect().center())
    if not tray or not window.tray:
        window.show()
    app.aboutToQuit.connect(lambda:window.timer.stop())
    return app.exec()
