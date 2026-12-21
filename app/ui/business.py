"""Restaurant evidence capture. No device transactions or printer protocols."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QGridLayout,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
    QPushButton, QSpinBox, QVBoxLayout)

from app.changes import compare
from app.settings import PATH_LABELS, ROLES, CHANGES, STAFF, device, clean
from app.timeutil import utc_ms, stamp, duration, MINUTE
from app.ui.common import (button, combo, Page, panel, hbox, line, metric, show_details, Table,
                           when_control, when_ms, text)
from app.ui.theme import label
from app.view import context


from app.localization import STAFF_BS


def problem(parent, action, fixed=None):
    captured=utc_ms() if fixed is None else fixed
    bs = (getattr(parent,"view",None) or {}).get("settings",{}).get("language")=="bs"
    dialog=QDialog(parent)
    dialog.setWindowTitle("Prijavite problem" if bs else "Report a problem")
    dialog.setMinimumWidth(510)
    b=QVBoxLayout(dialog)
    b.setContentsMargins(20,20,20,18)
    b.setSpacing(12)
    b.addWidget(label("Šta se dogodilo?" if bs else "What happened?", "title"))
    b.addWidget(line("Odaberite događaj da ga odmah zabilježite. Napomenu možete dodati naknadno."
                     if bs else "Choose one event to save it immediately. You can add a note later."))
    minutes=QSpinBox()
    minutes.setRange(0,1440)
    if bs:
        minutes.setPrefix("Prije ")
    minutes.setSuffix(" min" if bs else " min ago")
    minutes.setSpecialValueText("Upravo sada" if bs else "Just now")
    minutes.setMinimumHeight(32)
    when=label(stamp(captured))
    minutes.valueChanged.connect(lambda m:when.setText(stamp(captured-m*MINUTE)))
    b.addLayout(hbox(when,None,minutes))
    grid=QGridLayout()
    grid.setSpacing(8)
    b.addLayout(grid)
    def save(topic):
        action("record",{"kind":"staff","ts_ms":captured-minutes.value()*MINUTE,
                         "data":{"type":topic,"reported_ms":captured,"note":""}})
        dialog.accept()
    for i,topic in enumerate(STAFF):
        btn=button(STAFF_BS[i] if bs else topic,lambda value=topic:save(value))
        btn.setMinimumHeight(48)
        btn.setAutoDefault(False)
        grid.addWidget(btn,i//2,i%2)
    b.addWidget(line("VERA povezuje mjerenja pet minuta prije i poslije događaja. Ne unosite podatke o gostima."
                     if bs else "VERA will link the five minutes before and after this time. No customer details are needed."))
    b.addLayout(hbox(None,button("Odustani" if bs else "Cancel",dialog.reject,"ghost")))
    dialog.exec()


def edit_device(parent,action,view,old=None):
    dialog=QDialog(parent)
    dialog.setWindowTitle("Confirm device")
    dialog.setMinimumWidth(480)
    body=QVBoxLayout(dialog)
    body.setSpacing(12)
    body.addWidget(label("Confirm a restaurant device","h2"))
    body.addWidget(line("Check the equipment label or ask the installer. A previous IP address does not establish identity."))
    form=QFormLayout()
    name=QLineEdit()
    name.setMaxLength(80)
    role=combo(ROLES)
    conn=combo(PATH_LABELS)
    conn.setCurrentText("Unknown")
    addr=QLineEdit()
    addr.setPlaceholderText("Confirmed private IPv4 address")
    for title,widget in (("Name",name),("Role",role),("Connection",conn),("Address",addr)):
        form.addRow(title,widget)
    conn.currentTextChanged.connect(lambda s:addr.setEnabled(s!="USB"))
    if old:
        name.setText(old["name"])
        conn.setCurrentText(old["connection"])
        role.setCurrentText(old["role"])
        addr.setText(old["address"])
    body.addLayout(form)
    body.addWidget(line("Network devices receive a small ICMP echo only on the confirmed local subnet. USB devices have no network test."))
    confirm=QCheckBox("I verified this role and connection with the restaurant.")
    body.addWidget(confirm)
    error=line()
    body.addWidget(error)
    def save():
        try:
            if not confirm.isChecked():
                raise ValueError("Confirm the identity first.")
            result=device(name.text(),role.currentText(),conn.currentText(),addr.text(),
                          old["id"] if old else "")
            devices=[d for d in view["settings"]["devices"] if d["id"]!=result["id"]]
            from app.settings import validate
            validate({**view["settings"],"devices":devices+[result]})
            action("settings",{"devices":devices+[result]})
            dialog.accept()
        except ValueError as e:
            error.setText(str(e))
    body.addLayout(hbox(None,button("Cancel",dialog.reject),button("Save device",save,"primary")))
    dialog.exec()


def record_change(parent,action):
    dlg=QDialog(parent)
    dlg.setWindowTitle("Record a change")
    dlg.setMinimumWidth(475)
    body=QVBoxLayout(dlg)
    body.addWidget(label("Record completed work","h2"))
    body.addWidget(line("This is a log entry only. VERA never applies the change."))
    form=QFormLayout()
    topic=combo(CHANGES)
    when=when_control()
    note=QPlainTextEdit()
    note.setPlaceholderText("Optional details. Leave out customer information, keys and passwords.")
    note.setMaximumHeight(100)
    form.addRow("Intervention",topic)
    form.addRow("Sarajevo time",when)
    form.addRow("Notes",note)
    body.addLayout(form)
    def save():
        try:
            at=when_ms(when)
            if at>utc_ms():
                raise ValueError("Choose a completed intervention.")
            action("record",{"kind":"change","ts_ms":at,
                             "data":{"type":topic.currentText(),"note":clean(note.toPlainText(),600)}})
            dlg.accept()
        except ValueError as exc:
            QMessageBox.warning(dlg,"Time",str(exc))
    body.addLayout(hbox(None,button("Cancel",dlg.reject),button("Record change",save,"primary")))
    dlg.exec()


class DevicePage(Page):
    def __init__(self,action,operations=False):
        super().__init__(action,"Restaurant operations" if operations else "Device inventory",
                         "A reply proves network reachability only. It cannot confirm an order, payment or print job.")
        self.operations=operations
        self.head.addWidget(button("Confirm device",lambda:edit_device(self,action,self.view),"primary"))
        if operations:
            self.head.addWidget(button("Report a problem",lambda:action("report",{})))
        self.message=line()
        self.body.addWidget(self.message)
        area=self.section("Confirmed equipment","Double-click a device for recent responses and correlated events.")
        self.table=Table(["Device","Role","Connection","Address","Last check","Response","Missed*"],245)
        self.table.cellDoubleClicked.connect(lambda r,c:self.examine(self.table.payload(r)))
        area.addWidget(self.table)
        area.addLayout(hbox(line("* Missed replies in the last 90 seconds, across monitored paths."),None,
                            button("View evidence",lambda:self.examine(self.table.payload())),
                            button("Edit selected",self.edit)))
        if operations:
            area=self.section("Reported by staff")
            self.staff=Table(["Sarajevo time","Problem","Operator note"],170,2)
            area.addWidget(self.staff)
            area.addLayout(hbox(None,button("Review staff reports",lambda:self.nav("staff"))))
        else:
            area=self.section("Previously observed addresses","Historical only. VERA will not contact these addresses without device confirmation.")
            area.addWidget(line("192.168.100.35     ·     192.168.100.36     ·     192.168.100.38     ·     192.168.100.239"))
            area.addLayout(hbox(line("Confirm the identity at the terminal, printer or access point."),None,
                                button("Verify site",lambda:self.nav("settings"))))

    def edit(self):
        item=self.table.payload()
        if item:
            edit_device(self,self.action,self.view,item)
        else:
            QMessageBox.information(self,"Select equipment","Select a confirmed device to edit it.")

    def examine(self,item):
        if not item:
            QMessageBox.information(self,"Select equipment","Confirm a device and select its row first.")
            return
        def work(db):
            now=utc_ms()
            matches=[]
            for r in db.samples(now-24*60*MINUTE,now,kind="device",limit=30000):
                if r["target"]==item["id"]:
                    matches.append(r)
            ok=[r for r in matches if r["outcome"]=="SUCCESS"]
            missing=[r for r in matches if r["outcome"]!="SUCCESS"]
            related=[]
            for record in db.records("incident",now-24*60*MINUTE,now):
                i=record["data"]
                if any(i["start_ms"]-5000 <= r["requested_ms"] <= (i.get("end_ms") or now)+5000 for r in missing):
                    related.append(stamp(i["start_ms"])+"   "+i["title"])
            return {"Device":item["name"], "Connection":item["connection"],
                    "Scope":"Last 24 hours, up to the latest 30,000 device probes",
                    "Last reachable":stamp(ok[-1]["finished_ms"] if ok else None),
                    "Replies":len(ok),"Other outcomes":len(missing),
                    "Latest responses":[[stamp(r["started_ms"]),r["path"],r["outcome"],r["latency_ms"]]
                                        for r in reversed(matches[-50:])],
                    "Overlapping incidents":related,
                    "Limit":"Selected-source ICMP. Physical egress and application functions are unproven."}
        self.action("work",{"fn":work,"then":lambda data:show_details(self,"Device evidence",data),
                            "label":"Reading device history"})

    def refresh(self,v):
        super().refresh(v)
        self.message.setText("Monitoring confirmed local devices." if v["onsite"] and v["devices"] else
            "Waiting for the confirmed restaurant network. Device probes are paused." if not v["onsite"]
            else "Confirm a POS, printer or access point to begin recording its availability.")
        devices=v["devices"]
        rows=[]
        for d in devices:
            misses=sum(r["target"]==d["id"] and r["kind"]=="device" and r["outcome"]=="TIMEOUT"
                       for r in v["raw"])
            rows.append((d["name"],d["role"],d["connection"],d["address"] or "USB",
                         d["status"],metric(d["latency_ms"]," ms"),misses))
        self.table.fill(rows,devices,"No confirmed devices yet.")
        if self.operations:
            self.staff.fill([(stamp(r["ts_ms"]),r["data"].get("type"),r["data"].get("note"))
                             for r in v["staff"][:20]],empty="No operational problems reported.")


class LogPage(Page):
    def __init__(self,action,changes=False):
        self.changes=changes
        super().__init__(action,"Interventions" if changes else "Staff reports",
            "Compare the same hours one week earlier. Logging work never changes network equipment."
            if changes else "Select an event to reconstruct five minutes on either side. All times are local to Sarajevo.")
        self.head.addWidget(button("Record change" if changes else "Report a problem",
            lambda:record_change(self,action) if changes else action("report",{}),"primary"))
        section=self.section("Change log" if changes else "Problem log")
        self.table=Table(["Recorded event","Sarajevo time","Notes"],210,2)
        self.table.cellClicked.connect(lambda r,c:self.select(self.table.payload(r)))
        section.addWidget(self.table)
        self.note=button("Add or edit note", self.edit_note)
        self.export=button("Export report",self.export_record)
        self.replay=button("Open replay",lambda:action("replay",{"id":self.current["id"]}))
        section.addLayout(hbox(None,self.note,self.replay,self.export))
        self.area=self.section("Before and after" if changes else "Correlated checks")
        self.summary=line()
        self.area.addWidget(self.summary)
        columns=(["Metric","Earlier period","After work","Difference"] if changes else
                 ["Path","Service","Target","Replies","Failed","Unknown","First failure","Next reply"])
        self.results=Table(columns,235,0 if changes else 2)
        self.area.addWidget(self.results)
        self.foot=line()
        self.area.addWidget(self.foot)
        self.current=None
        self.last_query=0
        self.pending=False

    def export_record(self):
        self.action("export",{"report":"intervention" if self.changes else "staff",
                              "record_id":self.current["id"],"anchor":self.current["ts_ms"]})

    def edit_note(self):
        if not self.current:
            return
        record=self.current
        note,ok=QInputDialog.getMultiLineText(self,"Local note",
            "Do not include customer, payment or credential information.",record["data"].get("note",""))
        if ok:
            self.action("record",{"kind":record["kind"],"ts_ms":record["ts_ms"],
                       "record_id":record["id"],"data":{**record["data"],"note":clean(note,600)}})

    def select(self,item):
        self.current=item
        for b in (self.note,self.export,self.replay):
            b.setEnabled(bool(item))
        if not item:
            self.summary.setText("Record an intervention to start a comparison." if self.changes else
                                 "No staff report is selected.")
            self.results.fill([])
            self.foot.setText("")
            return
        at=item["ts_ms"]
        self.last_query=utc_ms()
        self.summary.setText("Reading local evidence…")
        self.pending=True
        def finish(result):
            self.pending=False
            if self.current and self.current["id"]==item["id"]:
                self.display(result)
        def work(db):
            return compare(db,at,max(at+1,utc_ms())) if self.changes else context(db,at)
        self.action("work",{"fn":work,"then":finish})

    def display(self,result):
        if self.changes:
            a,b=result["before"],result["after"]
            self.summary.setText(result["verdict"]+"   ·   "+stamp(a["start"])+"   compared with   "+stamp(b["start"]))
            rows=[]
            for k,title,unit in (("coverage","Coverage","%"),("availability","Observed availability","%"),
                                 ("n","Observations",""),("incidents","Incidents",""),
                                 ("gateway_ms","Mean gateway reply"," ms"),("dns","DNS success","%"),
                                 ("loss","Gateway echo loss","%"),("pos","POS-related reports","")):
                x,y=a[k],b[k]
                rows.append((title,metric(x,unit,2 if unit else 0),metric(y,unit,2 if unit else 0),
                             metric(y-x," pp" if unit=="%" else unit,2) if None not in (x,y) else "—"))
            self.results.fill(rows)
            self.foot.setText(" ".join(result["warnings"]+[result["caveat"]]))
        else:
            at=self.current["ts_ms"]
            self.summary.setText(stamp(at-5*MINUTE)+"   –   "+stamp(at+5*MINUTE)+
                ("    ·    Collecting follow-up evidence" if utc_ms()<at+5*MINUTE else ""))
            self.results.fill([(p,k,t[:24],d["passed"],d["failed"],d["unknown"],
                               stamp(d["first_bad"],"%H:%M:%S"),stamp(d["first_ok_after"],"%H:%M:%S"))
                               for (p,k,t),d in result.items()])
            failed=sum(d["failed"] for d in result.values())
            self.foot.setText("A failed check overlaps this report. Review the event order before assigning a cause."
                if failed else "No confirmed network failure in available checks. Check coverage and the affected application or device.")

    def refresh(self,v):
        super().refresh(v)
        records=v["changes" if self.changes else "staff"]
        self.table.fill([(r["data"].get("type"),stamp(r["ts_ms"]),r["data"].get("note") or "—")
                         for r in records],records,"No interventions recorded." if self.changes else "No staff reports yet.")
        if not records:
            self.select(None)
        elif self.current is None or self.current["id"] not in {r["id"] for r in records}:
            self.table.selectRow(0)
            self.select(records[0])
        else:
            self.current=next(r for r in records if r["id"]==self.current["id"])
            if not self.pending and utc_ms()-self.last_query > (120000 if self.changes else 15000):
                self.select(self.current)
