"""Local export, evidence selection and quarantined legacy imports."""
from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtWidgets import QDialog, QFormLayout, QVBoxLayout, QPlainTextEdit, QFileDialog
from PySide6.QtCore import Qt

from app.ui.common import Page,Table,hbox,line,button,combo,show_details
from app.ui.theme import label
from app.timeutil import stamp,utc_ms,midnight,MINUTE,DAY

REPORT_LABELS={
    "management":"Management summary","technical":"Technical observations","isp":"ISP investigation",
    "incident":"Incident dossier","staff":"Staff correlation","intervention":"Before and after",
    "hourly":"Hourly summary","weekly":"Weekly reliability"}
FORMATS={"pdf":"PDF · private","html":"HTML · private","csv":"CSV · sanitized",
         "json":"JSON · sanitized","zip":"ZIP · sanitized diagnostic package"}


def export_dialog(parent,action,view,pre):
    dialog=QDialog(parent)
    dialog.setWindowTitle("Export locally")
    dialog.resize(610,440)
    b=QVBoxLayout(dialog)
    b.setContentsMargins(18,18,18,18)
    b.setSpacing(12)
    b.addWidget(label("Export evidence","title"))
    msg=line("Private reports can include local equipment details or notes. Use the sanitized ZIP for review before sharing. Nothing is uploaded.")
    b.addWidget(msg)
    form=QFormLayout()
    form.setSpacing(9)
    report=combo(REPORT_LABELS.values())
    report.setCurrentIndex(list(REPORT_LABELS).index(pre.get("report","management")))
    mode=combo(FORMATS.values())
    mode.setCurrentIndex(list(FORMATS).index(pre.get("fmt","pdf")))
    lang=combo(["English","Bosanski · ijekavica"])
    lang.setCurrentIndex(int(view["settings"]["language"]=="bs"))
    record=combo([])
    form.addRow("Report",report)
    form.addRow("Event",record)
    form.addRow("File type",mode)
    form.addRow("Language",lang)
    b.addLayout(form)
    start,end=pre.get("start_ms",view["start_ms"]),pre.get("end_ms",view["end_ms"])
    period=line()
    b.addWidget(period)
    def bounds():
        kind=list(REPORT_LABELS)[report.currentIndex()]
        item=record.currentData()
        if item and kind in ("staff","incident","intervention"):
            at=item.get("ts_ms",item.get("start_ms"))
            if kind=="intervention":
                return at-7*DAY,min(view["now_ms"],at+7*DAY)
            return at-5*MINUTE,(item.get("end_ms") or (at if kind=="staff" else view["now_ms"]))+5*MINUTE
        return start,end
    def update_period():
        lo,hi=bounds()
        period.setText("Sarajevo    "+stamp(lo)+"   –   "+stamp(hi))
    def populate():
        kind=list(REPORT_LABELS)[report.currentIndex()]
        record.clear()
        choices=view.get({"staff":"staff","incident":"incidents","intervention":"changes"}.get(kind,""),[])
        record.setEnabled(bool(choices))
        for i,item in enumerate(choices):
            at=item.get("ts_ms",item.get("start_ms"))
            record.addItem(stamp(at)+"  ·  "+(item.get("title") or item.get("data",{}).get("type") or "Record"),item)
            if item["id"]==pre.get("record_id"):
                record.setCurrentIndex(i)
        if not choices:
            record.addItem("No event selected")
        update_period()
    populate()
    report.currentIndexChanged.connect(populate)
    record.currentIndexChanged.connect(update_period)
    error=line()
    b.addWidget(error)
    def save():
        kind=list(REPORT_LABELS)[report.currentIndex()]
        item=record.currentData()
        if kind in ("incident","staff","intervention") and not item:
            error.setText("There is no matching record. Choose a different report.")
            return
        lo,hi=bounds()
        action("generate",{"report":kind,"fmt":list(FORMATS)[mode.currentIndex()],
               "language":("en","bs")[lang.currentIndex()],"start_ms":lo,"end_ms":hi,
               "record_id":item.get("id") if item else None})
        dialog.accept()
    b.addLayout(hbox(None,button("Cancel",dialog.reject),button("Save local file",save,"primary")))
    dialog.exec()


class ReportPage(Page):
    def __init__(self,action):
        super().__init__(action,"Reports","Generate a local file from recorded evidence. No report or measurement is sent automatically.")
        self.head.addWidget(button("Export diagnostic package",lambda:action("export",{"report":"technical","fmt":"zip"}),"primary"))
        area=self.section("Choose a report","PDF and HTML are for private review. CSV, JSON and diagnostic ZIP use a restricted field list.")
        for keys in (("management","technical","isp","weekly"),("incident","staff","intervention","hourly")):
            area.addLayout(hbox(*[button(REPORT_LABELS[key],lambda k=key:action("export",{"report":k}))
                                  for key in keys],None))
        self.status=line()
        self.status.setMinimumWidth(395)
        area.addLayout(hbox(self.status,button("Export today’s report",lambda:action("today",{}))))
        area=self.section("Saved locally","Double-click a row for the absolute path. Use Copy path to locate a file without opening it.")
        self.table=Table(["Time","Type","Language","Filename"],190,3)
        self.table.cellDoubleClicked.connect(lambda r,c:self.details(self.table.payload(r)))
        area.addWidget(self.table)
        self.copy=button("Copy path",self.copy_path)
        area.addLayout(hbox(None,self.copy))
        area=self.section("LEGACY — WIRELESS MEASUREMENTS","RestaurantWatch files remain unchanged. History is recalculated into a separate local database and never mixed with verified paths.")
        self.old=line()
        area.addWidget(self.old)
        area.addLayout(hbox(button("Import folder",lambda:action("legacy",{"directory":True})),
                         button("Import CSV",lambda:action("legacy",{"directory":False})),
                         button("Historical analysis",lambda:action("legacy",{"summary":True})),None))

    def details(self,r):
        if r:
            show_details(self,"Local report",r["data"])

    def copy_path(self):
        from app.ui.common import copy
        if self.table.payload():
            copy(self.table.payload()["data"]["path"])

    def refresh(self,v):
        super().refresh(v)
        self.status.setText("Selected interval     "+stamp(v["start_ms"])+"    –    "+stamp(v["end_ms"]))
        self.old.setText("Prior folders     "+("   ·   ".join(v["system"]["legacy"]) or
                          "No original folders detected on this PC. Select a recording to import."))
        records=v.get("reports",[])
        self.table.fill([(stamp(r["ts_ms"]),r["data"]["type"].title(),r["data"]["language"].upper(),
                          Path(r["data"]["path"]).name) for r in records],records,"Reports will appear here after export.")
        if records and self.table.currentRow()<0:
            self.table.selectRow(0)
        self.copy.setEnabled(bool(records))
