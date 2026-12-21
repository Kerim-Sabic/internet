"""Incident dossier, evidence waterfall and local time-locked replay."""
from __future__ import annotations

import time
from bisect import bisect_right

from PySide6.QtCore import Qt, QRectF, QTimer, QSignalBlocker
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QGridLayout, QSlider, QPlainTextEdit, QWidget, QSizePolicy

from app.investigation import Replay, narrative, timing, equipment_links
from app.timeutil import MINUTE, utc_ms, duration, stamp
from app.ui.charts import ChartPanel
from app.ui.common import Page, Table, hbox, line, button, combo, panel, show_details, copy, text, metric
from app.ui.theme import font, label
from app.ui.topology import TopologyCanvas


class IncidentPage(Page):
    def __init__(self,action):
        super().__init__(action,"Incidents","Each episode groups supporting observations. Inspect the timing bounds before attributing downtime.")
        self.head.addWidget(button("Report a problem",lambda:action("report",{}),"primary"))
        self.current=None
        self.table=Table(["First observed","Episode","State","Confidence","Elapsed"],220,1)
        self.table.cellClicked.connect(lambda i,c:self.pick(self.table.payload(i)))
        self.table.cellDoubleClicked.connect(lambda i,c:self.replay())
        self.body.addWidget(self.table)
        self.tools=[button("Replay",self.replay,"primary"),button("Export evidence",self.export),
                    button("Inspect record",lambda:show_details(self,"Incident record",self.current)),
                    button("Copy summary",lambda:copy(self.summary.text()+"\n"+self.detail.text()))]
        self.body.addLayout(hbox(*self.tools,None))
        frame=self.section("What happened")
        self.summary=line()
        self.detail=line()
        self.equipment=line()
        frame.addWidget(self.summary)
        frame.addWidget(self.detail)
        frame.addWidget(self.equipment)
        self.times=Table(["Boundary","Sarajevo time","Meaning"],173,2)
        frame.addWidget(self.times)
        self.pick(None)

    def replay(self):
        if self.current:
            self.action("replay",{"id":self.current["id"]})

    def export(self):
        if self.current:
            self.action("export",{"report":"incident","record_id":self.current["id"],
                                   "anchor":self.current["start_ms"]})

    def pick(self,i):
        self.current=i
        for b in self.tools:
            b.setEnabled(bool(i))
        if not i:
            self.summary.setText("No recorded incident is selected. VERA preserves individual checks even when there is not enough evidence to open an incident.")
            self.detail.clear()
            self.equipment.clear()
            self.times.hide()
            return
        self.summary.setText(narrative(i))
        self.times.show()
        rows=[]
        for title,key in (("Evidence","evidence"),("Contrary evidence","contradictions"),
                          ("Alternatives","alternatives"),("Unknowns","missing"),
                          ("Next test","next_test"),("Recommended action","action")):
            v=i.get(key)
            if v:
                rows.append(title+"\n"+("  ·  ".join(map(str,v)) if isinstance(v,list) else str(v)))
        self.detail.setText("\n\n".join(rows))
        self.times.fill([(k,stamp(t),desc) for (k,t),desc in zip(timing(i).items(),(
            "Onset could be anywhere after this observation.","Earliest supporting failure.",
            "A reply returned. Stability still needs checking.","Recovery threshold reached."))])
        self.equipment.clear()
        def loaded(data):
            if self.current and self.current["id"]==i["id"]:
                self.equipment.setText("\n".join(data) if data else "No overlapping equipment evidence was found.")
        self.action("work",{"fn":lambda db:equipment_links(db,i["start_ms"],i.get("end_ms") or utc_ms()),"then":loaded})

    def refresh(self,v):
        super().refresh(v)
        incidents=v["incidents"]
        self.table.fill([(stamp(i["start_ms"]),i["title"],i["status"],i["confidence"],
                          duration((i.get("end_ms") or v["now_ms"])-i["start_ms"])) for i in incidents],
                        incidents,"No incident episodes recorded.")
        if incidents:
            sel=next((i for i in incidents if self.current and i["id"]==self.current["id"]),incidents[0])
            if sel!=self.current:
                self.pick(sel)
                self.table.selectRow(incidents.index(sel))
        elif self.current:
            self.pick(None)


class Sequence(QWidget):
    """Actual failure/reply marks. No inferred bar through missing evidence."""
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(90)
        self.model=None
        self.cursor=None

    def set_model(self,model):
        self.model=model
        self.setMinimumHeight(56+22*min(24,len(model.waterfall)))
        self.update()

    def paintEvent(self,ev):
        p=QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(),QColor("#0B1018"))
        p.setPen(QColor("#A4B0C2"))
        p.setFont(font(12))
        m=self.model
        if not m or not m.waterfall:
            p.drawText(14,30,"No service checks in this interval.")
            p.end()
            return
        margin=min(292,int(self.width()*.36))
        def x(t):
            return round(margin+(t-m.start)/max(1,m.end-m.start)*(self.width()-margin-16))
        for i in range(6):
            t=m.start+int((m.end-m.start)*i/5)
            p.setPen(QColor("#222D3C"))
            p.drawLine(x(t),30,x(t),self.height()-12)
            p.setPen(QColor("#A4B0C2"))
            p.drawText(x(t)-25 if i<5 else x(t)-51,20,stamp(t,"%H:%M:%S"))
        p.drawText(12,20,"Last good   /   failure   /   next reply")
        for j,series in enumerate(m.waterfall[:24]):
            y=44+22*j
            p.setPen(QColor("#CBD5E3"))
            name="   ".join(series["key"])
            p.drawText(12,y+4,p.fontMetrics().elidedText(name,Qt.TextElideMode.ElideRight,margin-28))
            p.setPen(QColor("#222D3C"))
            p.drawLine(margin,y,self.width()-16,y)
            for field,color in (("healthy","#579DFF"),("failure","#FF626B"),("recovery","#36D399")):
                t=series[field]
                if t:
                    p.setPen(QPen(QColor(color),2))
                    if field=="failure":
                        p.drawLine(x(t)-3,y-3,x(t)+3,y+3)
                        p.drawLine(x(t)-3,y+3,x(t)+3,y-3)
                    else:
                        p.drawEllipse(QRectF(x(t)-3,y-3,6,6))
        if self.cursor:
            p.setPen(QColor("#F5B84B"))
            p.drawLine(x(self.cursor),30,x(self.cursor),self.height()-12)
        p.end()


class ReplayPage(Page):
    def __init__(self, action):
        super().__init__(action,"Incident replay","Scrub through recorded checks. A blank interval contains no evidence. Times are shown in Europe/Sarajevo.")
        self.reload_btn=button("Refresh evidence",self.reload)
        self.head.addWidget(self.reload_btn)
        self.picker=combo([])
        self.picker.setMinimumContentsLength(25)
        self.picker.activated.connect(lambda i:self.load(self.picker.itemData(i)))
        self.body.addWidget(self.picker)
        self.info=line()
        self.body.addWidget(self.info)
        self.model=None
        self.generation=0
        self.entries=[]
        self.selected_id=None
        self.controls,controls=panel()
        self.body.addWidget(self.controls)
        self.play=button("Play",self.toggle,"primary")
        self.speed=combo(["1×","2×","5×","10×"])
        self.speed.setMinimumContentsLength(4)
        self.speed.currentIndexChanged.connect(self.reset_clock)
        self.jump=combo([])
        self.jump.activated.connect(self.jump_to)
        self.position=label("","mono")
        self.previous=button("Earlier",lambda:self.load(self.model.item,self.model.start-20*MINUTE))
        self.next=button("Later",lambda:self.load(self.model.item,self.model.end+5*MINUTE))
        controls.addLayout(hbox(self.play,self.speed,self.jump,self.previous,self.next,None,self.position))
        self.slider=QSlider(Qt.Orientation.Horizontal)
        self.slider.setMinimumHeight(26)
        self.slider.valueChanged.connect(self.at)
        self.slider.sliderPressed.connect(self.pause)
        self.slider.setStyleSheet("QSlider::groove:horizontal{height:4px;background:#354156}"
                              "QSlider::handle:horizontal{background:#579DFF;width:12px;margin:-5px 0;border-radius:5px}"
                              "QSlider::sub-page:horizontal{background:#579DFF}")
        controls.addWidget(self.slider)
        self.content_area,self.area=panel("Recorded state")
        self.body.addWidget(self.content_area)
        self.frame_summary=line()
        self.area.addWidget(self.frame_summary)
        self.topology=TopologyCanvas(self)
        self.topology.setMinimumHeight(330)
        self.topology.setMaximumHeight(390)
        self.table=Table(["Path","Probe","Observed at","Result","Time"],350,1)
        self.table.cellDoubleClicked.connect(lambda r,c:show_details(self,"Recorded observation",self.table.payload(r)))
        split=hbox()
        split.addWidget(self.topology,5)
        split.addWidget(self.table,5)
        self.area.addLayout(split)
        self.port_info=line()
        self.area.addWidget(self.port_info)
        self.sequence=Sequence()
        self.area.addWidget(label("Failure and recovery order","h2"))
        self.area.addWidget(self.sequence)
        self.charts=ChartPanel(self.chart_action)
        self.charts.setMinimumHeight(610)
        self.area.addWidget(self.charts)
        self.events=Table(["Time","Source","Recorded event"],208,2)
        self.area.addWidget(self.events)
        self.timer=QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.play_tick)
        self.controls.hide()
        self.content_area.hide()
        self.info.setText("A staff report, change or incident creates a replay. No example data is loaded.")
        self.reload_btn.setEnabled(False)

    def chart_action(self,name,payload):
        if name=="range" and self.model:
            self.pause()
            self.slider.setValue(max(0,payload["start_ms"]-self.model.start))
        else:
            self.action(name,payload)

    def choose(self,rid):
        self.selected_id=rid
        self.reload()

    def reload(self):
        if self.entries:
            self.load(next((e for e in self.entries if e["id"]==self.selected_id),self.entries[0]))

    def load(self,item,focus=None):
        if not item:
            return
        self.pause()
        self.generation+=1
        token=self.generation
        self.selected_id=item["id"]
        self.info.setText("Loading recorded evidence…")
        self.controls.setEnabled(False)
        self.content_area.hide()
        def apply(model):
            if token!=self.generation:
                return
            self.controls.setEnabled(True)
            self.display(model,focus)
        self.action("work",{"fn":lambda db:Replay(db,item,focus),"then":apply})

    def display(self,m,focus=None):
        self.model=m
        self.info.setText(m.summary+"\n"+"\n".join(m.links[:3]))
        self.controls.show()
        self.content_area.show()
        self.previous.setEnabled(m.start>m.overall[0])
        self.next.setEnabled(m.end<m.overall[1])
        self.jump.clear()
        self.jump.addItem("Jump to…",None)
        for key,val in m.jump.items():
            if val:
                self.jump.addItem(key,val)
        self.sequence.set_model(m)
        self.charts.refresh({**m.history,"now_ms":m.end,"settings":self.view["settings"],
            "incidents":m.incidents,"staff":m.staff,"changes":m.changes})
        all_events=[(stamp(r["ts_ms"]),key,r["data"].get("type") or r["data"].get("category") or key)
                    for key,items in (("Staff",m.staff),("Intervention",m.changes),("System",m.events),
                                      ("Switch",m.hardware["switch"]),("Router",m.hardware["router"]))
                    for r in items if r["ts_ms"]>=m.start]
        self.events.fill(all_events,empty="No operator or equipment events in this interval.")
        with QSignalBlocker(self.slider):
            self.slider.setRange(0,max(0,m.end-m.start))
            self.slider.setValue(min(m.end,focus or m.anchor)-m.start)
        self.at(self.slider.value())

    def jump_to(self,i):
        t=self.jump.itemData(i)
        if t is not None:
            self.pause()
            if not self.model.start<=t<=self.model.end and self.model.overall[0]<=t<=self.model.overall[1]:
                self.load(self.model.item,t)
            else:
                self.slider.setValue(t-self.model.start)
        self.jump.setCurrentIndex(0)

    def at(self,offset):
        m=self.model
        if not m:
            return
        ts=m.start+offset
        self.position.setText(stamp(ts,"%d %b   %H:%M:%S.")+f"{ts%1000:03d}")
        frame=m.frame(ts,self.view["settings"])
        self.topology.set_view(frame)
        self.sequence.cursor=ts
        self.sequence.update()
        self.charts.set_cursor(ts)
        visible=[r for r in frame["latest"] if r["kind"] in (
                 "link","gateway","internet","tcp","dns","https","device","wifi","counters","health","gap")]
        self.table.fill([(r["path"],r["kind"]+" · "+r["target"][:30],
                 stamp(r["finished_ms"],"%H:%M:%S"),r["outcome"],metric(r["latency_ms"]," ms"))
                 for r in visible],visible,"No completed checks yet.")
        self.frame_summary.setText("   •   ".join(path+"   "+p["verification"].replace("_"," ").title()
              for path,p in frame["paths"].items())+"     /     Last completed observations within 90 s")
        hardware=frame["switch"][:1]
        parts=[]
        if hardware:
            rec=hardware[0]
            parts.append("Switch reading "+stamp(rec["ts_ms"])+"    "+"   ·   ".join(
                f'P{p["port"]} {p.get("link") or "unknown"}' for p in rec["data"].get("ports",[])))
        if frame["router"]:
            parts.append("Router reading "+stamp(frame["router"][0]["ts_ms"]))
        if frame["staff"]:
            parts.append("Staff   "+str(frame["staff"][0]["data"].get("type")))
        self.port_info.setText("\n".join(parts) or "No preceding equipment snapshot or staff report in this replay.")

    def reset_clock(self):
        self.started=time.perf_counter()
        self.origin=self.slider.value() if hasattr(self,"slider") else 0

    def play_tick(self):
        step=(1,2,5,10)[self.speed.currentIndex()]
        self.slider.setValue(self.origin+round((time.perf_counter()-self.started)*1000*step))
        if self.slider.value()>=self.slider.maximum():
            self.pause()

    def pause(self):
        self.timer.stop()
        self.play.setText("Play")

    def toggle(self):
        if self.timer.isActive():
            self.pause()
        elif self.model:
            if self.slider.value()>=self.slider.maximum():
                self.slider.setValue(0)
            self.reset_clock()
            self.timer.start()
            self.play.setText("Pause")

    def hideEvent(self,event):
        self.pause()
        super().hideEvent(event)

    def refresh(self,v):
        super().refresh(v)
        items=v["incidents"]+v["staff"]+v["changes"]
        entries=sorted(items,key=lambda r:r.get("ts_ms",r.get("start_ms",0)),reverse=True)
        if entries!=self.entries:
            self.entries=entries
            with QSignalBlocker(self.picker):
                self.picker.clear()
                for i,r in enumerate(entries):
                    t=r.get("ts_ms",r.get("start_ms"))
                    self.picker.addItem(stamp(t)+"    ·    "+str(r.get("title") or r.get("data",{}).get("type","Record")),r)
                    if self.selected_id==r["id"]:
                        self.picker.setCurrentIndex(i)
            self.reload_btn.setEnabled(bool(entries))
            if entries and not self.model:
                self.reload()
        self.picker.setEnabled(bool(entries))
