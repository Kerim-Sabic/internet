"""Compact, accessible controls shared by the engineering and operations pages."""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

from PySide6.QtCore import Qt, QDateTime, QDate, QTime, QSignalBlocker, QSize
from PySide6.QtGui import QFontDatabase, QGuiApplication, QColor, QFont, QKeySequence
from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QFrame, QHBoxLayout,
    QHeaderView, QLabel, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget, QAbstractItemView, QDateTimeEdit,
    QComboBox, QFormLayout, QGridLayout)

from app.timeutil import ZONE, local, utc_ms, stamp
from app.ui.theme import C, font, label


def prepare_fonts(app):
    if not QFontDatabase.families():
        fonts = Path(os.environ.get("WINDIR","C:/Windows"))/"Fonts"
        for family in ("segoeui","seguisb","segoeuib","consola","consolab"):
            QFontDatabase.addApplicationFont(str(fonts/(family+".ttf")))


def metric(value,unit="",precision=1):
    return f"{value:,.{precision}f}{unit}" if isinstance(value,(int,float)) else "—"


def mb(value):
    if not isinstance(value,(int,float)):
        return "—"
    if value >= 1<<30:
        return f"{value/(1<<30):.2f} GiB"
    return f"{value/(1<<20):.1f} MiB"


def text(value):
    if value is None or value=="":
        return "—"
    if isinstance(value,bool):
        return "Yes" if value else "No"
    if isinstance(value,(list,tuple,dict)):
        return json.dumps(value,ensure_ascii=False,indent=2)
    return str(value)


def button(caption, fn, kind=""):
    b = QPushButton(caption)
    b.setMinimumHeight(32)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if kind:
        b.setProperty("kind",kind)
    b.clicked.connect(lambda checked=False:fn())
    return b


def combo(items):
    q = QComboBox()
    q.addItems(list(items))
    q.setMinimumHeight(31)
    q.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    q.setMinimumContentsLength(10)
    return q


def hbox(*widgets):
    layout = QHBoxLayout()
    layout.setSpacing(8)
    wrap = any(isinstance(w,QLabel) and w.wordWrap() for w in widgets)
    for w in widgets:
        if w is None:
            if not wrap:
                layout.addStretch()
        else:
            layout.addWidget(w, int(isinstance(w,QLabel) and w.wordWrap()))
    return layout


def line(msg="",kind="muted"):
    w=label(msg,kind,True)
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return w


def panel(title="",hint=""):
    frame = QFrame()
    frame.setProperty("card",True)
    body = QVBoxLayout(frame)
    body.setContentsMargins(16,14,16,15)
    body.setSpacing(10)
    if title:
        body.addWidget(label(title,"h2"))
    if hint:
        body.addWidget(line(hint))
    return frame,body


def copy(value):
    QGuiApplication.clipboard().setText(value)


def show_details(parent, title, value):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.resize(720,510)
    layout = QVBoxLayout(dialog)
    layout.addWidget(label(title,"h2"))
    edit = QPlainTextEdit(text(value))
    edit.setReadOnly(True)
    edit.setFont(font(13,mono=True))
    layout.addWidget(edit)
    layout.addLayout(hbox(button("Copy",lambda:copy(edit.toPlainText())),None,
                          button("Close",dialog.accept,"primary")))
    dialog.exec()


class Cell(QTableWidgetItem):
    def __lt__(self, other):
        a,b=self.data(Qt.ItemDataRole.UserRole+1),other.data(Qt.ItemDataRole.UserRole+1)
        if isinstance(a,(float,int)) and isinstance(b,(float,int)):
            return a<b
        return self.text().casefold()<other.text().casefold()


class Table(QTableWidget):
    def __init__(self, headers, height=235, stretch=0):
        super().__init__(0,len(headers))
        self.setHorizontalHeaderLabels(headers)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(32)
        self.setShowGrid(False)
        self.setAlternatingRowColors(False)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setWordWrap(False)
        self.setMinimumHeight(height)
        self.setMaximumHeight(height)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.horizontalHeader().setMinimumSectionSize(78)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter)
        self.horizontalHeader().setFixedHeight(32)
        self.horizontalHeader().setSectionResizeMode(stretch,QHeaderView.ResizeMode.Stretch)
        self._full_height=height
        self._headers=headers
        self._stretch=stretch
        self._signature=None
        self._sizes=False
        self._rows=[]

    def fill(self, rows, payloads=None, empty="No observations in this interval."):
        rows=list(rows)
        data=list(payloads) if payloads is not None else rows
        empty_view=not rows
        if not rows:
            rows=[tuple(empty if j==0 else "" for j in range(self.columnCount()))]
            data=[None]
        sig = (repr(rows),repr([d.get("id") if isinstance(d,dict) else None for d in data]))
        selected_data = self.payload()
        self._rows=data
        if sig==self._signature:
            return
        self._signature=sig
        pos = self.verticalScrollBar().value()
        selected = self.currentRow()
        sorting = self.isSortingEnabled()
        with QSignalBlocker(self):
            self.setUpdatesEnabled(False)
            self.setSortingEnabled(False)
            self.clearSpans()
            self.setRowCount(len(rows))
            self.setFixedHeight(min(self._full_height, 48+32*len(rows)) if not empty_view else 87)
            for i,row in enumerate(rows):
                for j,v in enumerate(row):
                    shown = text(v) if v!="" else ""
                    cell = Cell(shown)
                    cell.setToolTip(shown)
                    cell.setData(Qt.ItemDataRole.UserRole,i)
                    if isinstance(v,(float,int)) and -(2**63) < v < 2**63:
                        cell.setData(Qt.ItemDataRole.UserRole+1,v)
                    if shown in ("SUCCESS","Working","Reachable","VERIFIED","Passed","Running","OK"):
                        cell.setForeground(QColor("#36D399"))
                    elif shown in ("TIMEOUT","No reply","CONFIRMED FAILURE","TLS_FAILURE","Failed"):
                        cell.setForeground(QColor("#FF626B"))
                    elif shown in ("MONITORING_GAP","UNVERIFIED","DISCONNECTED","Not tested",
                                   "WRONG_NETWORK","Not configured","PARTIALLY_VERIFIED"):
                        cell.setForeground(QColor("#F5B84B"))
                    self.setItem(i,j,cell)
            if empty_view:
                self.setSpan(0,0,1,self.columnCount())
                self.item(0,0).setForeground(QColor("#A4B0C2"))
                self.item(0,0).setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.setRowHeight(0,50)
            elif self.rowHeight(0)!=32:
                self.setRowHeight(0,32)
            if not self._sizes or data[0] is None:
                for j,title in enumerate(self._headers):
                    if j==self._stretch:
                        continue
                    width=max([self.fontMetrics().horizontalAdvance(str(title))+36]+[
                            self.fontMetrics().horizontalAdvance(text(row[j]))+28 for row in rows[:20] if not empty_view])
                    self.setColumnWidth(j,min(246,max(88,width)))
                self._sizes=data[0] is not None
            self.setSortingEnabled(sorting)
            if selected >= 0:
                # During a live refresh, a new row can be inserted above the selection.
                # Keep inspecting the same observation even under user sorting.
                def stable_id(item):
                    if isinstance(item,dict):
                        if item.get("id"):
                            return ("record",item["id"])
                        if "requested_ms" in item:
                            return tuple(item.get(k) for k in
                                         ("requested_ms","path","kind","target","generation"))
                    return None
                prior = stable_id(selected_data)
                if prior is not None:
                    selected = next((n for n in range(len(rows))
                                     if stable_id(self.payload(n)) == prior),-1)
                if 0<=selected<len(rows):
                    self.selectRow(selected)
                else:
                    self.clearSelection()
                    self.setCurrentCell(-1,-1)
            self.verticalScrollBar().setValue(pos)
            self.setUpdatesEnabled(True)

    def payload(self,row=None):
        row = self.currentRow() if row is None else row
        cell=self.item(row,0)
        if cell is None:
            return None
        idx=cell.data(Qt.ItemDataRole.UserRole)
        return self._rows[idx] if isinstance(idx,int) and 0<=idx<len(self._rows) else None

    def keyPressEvent(self,event):
        if event.matches(QKeySequence.StandardKey.Copy) and self.currentRow()>=0:
            copy("\t".join(self.item(self.currentRow(),j).text() for j in range(self.columnCount())))
        else:
            super().keyPressEvent(event)


class Page(QScrollArea):
    def __init__(self, action, title, description=""):
        super().__init__()
        self.action=action
        self.view={}
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.content=QWidget()
        self.content.setObjectName("recordPage")
        self.content.setStyleSheet("QWidget#recordPage{background:#080B11}")
        self.body=QVBoxLayout(self.content)
        self.body.setSpacing(14)
        self.body.setContentsMargins(20,16,20,24)
        self.body.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.head=hbox(label(title,"title"),None)
        self.body.addLayout(self.head)
        if description:
            self.body.addWidget(line(description))
        self.setWidget(self.content)

    def section(self, title="",hint=""):
        card,layout=panel(title,hint)
        self.body.addWidget(card)
        return layout

    def nav(self, page):
        self.action("navigate",{"page":page})

    def refresh(self, view):
        self.view=view


def when_control(when=None):
    d=local(when or utc_ms())
    control=QDateTimeEdit(QDateTime(QDate(d.year,d.month,d.day),QTime(d.hour,d.minute,d.second)))
    control.setDisplayFormat("dd MMM yyyy  HH:mm:ss")
    control.setCalendarPopup(True)
    control.setMinimumHeight(32)
    return control


def when_ms(control):
    d,t=control.date(),control.time()
    naive=dt.datetime(d.year(),d.month(),d.day(),t.hour(),t.minute(),t.second())
    aware=naive.replace(tzinfo=ZONE)
    if local(int(aware.timestamp()*1000)).replace(tzinfo=None)!=naive:
        raise ValueError("That Sarajevo time did not exist during the clock change.")
    if aware.utcoffset()!=aware.replace(fold=1).utcoffset():
        raise ValueError("Ambiguous Sarajevo time. Use the minutes-ago control for a recent report.")
    return int(aware.timestamp()*1000)
