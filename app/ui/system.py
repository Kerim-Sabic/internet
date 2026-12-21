"""Setup, diagnostics, storage, safety and reporting controls."""
from __future__ import annotations

import os
from pathlib import Path
from PySide6.QtCore import Qt, QTimer, QSignalBlocker
from PySide6.QtWidgets import (QCheckBox,QDialog,QFormLayout,QGridLayout,QHBoxLayout,QLabel,
    QLineEdit,QMessageBox,QPlainTextEdit,QScrollArea,QSpinBox,QTabWidget,QVBoxLayout,QWidget)

from app import alerts
from app.model import PATHS
from app.settings import validate
from app.timeutil import MINUTE, utc_ms, stamp, duration
from app.ui.common import button, combo, hbox, line, mb, metric, Page, panel, show_details, Table, text
from app.ui.theme import label


def ask(parent,title,message):
    return QMessageBox.question(parent,title,message,
        QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No)==QMessageBox.StandardButton.Yes


def spin(low,high):
    q=QSpinBox()
    q.setRange(low,high)
    q.setMinimumHeight(32)
    return q


PUBLIC_DISCLOSURE=("Allow small DNS queries, TCP handshakes and HTTPS checks on the confirmed site? "
    "This contacts the assigned resolvers, Cloudflare, Google, Quad9 and selected public domains. "
    "Services can see the network’s public IP. No diagnostic files or staff notes are sent. "
    "Disable this setting at any time to stop public checks.")


class Setup(QDialog):
    def __init__(self,parent,action,v):
        super().__init__(parent)
        self.action=action
        self.setWindowTitle("VERA NOC  ·  First run")
        self.resize(700,510)
        self.setMinimumWidth(550)
        b=QVBoxLayout(self)
        b.setContentsMargins(20,18,20,18)
        b.setSpacing(12)
        b.addWidget(label("Set up network monitoring","title"))
        self.record=line()
        b.addWidget(self.record)
        self.tabs=QTabWidget()
        b.addWidget(self.tabs,1)
        self.table1=Table(["System check","Detected"],305,1)
        self.table2=Table(["Check","Ethernet","Wi-Fi"],238,1)
        from PySide6.QtWidgets import QHeaderView
        self.table2.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tabs.addTab(self.table1,"1   System")
        path=QWidget()
        layout=QVBoxLayout(path)
        layout.addWidget(self.table2)
        layout.addWidget(line("A local reply does not verify an independent internet path. Public checks require approval in Settings."))
        self.tabs.addTab(path,"2   Paths")
        devices=QWidget()
        layout=QVBoxLayout(devices)
        layout.addWidget(label("Planned equipment","h2"))
        layout.addWidget(line("Huawei HG8247U · LAN1 to existing switch, Grandstream access points and printers. LAN2 to the new 25 m cable."))
        layout.addWidget(line("TL-SG105E V5.40 · Port 1 uplink, 2 POS, 3 monitoring dock. Ports 4 and 5 are reserved."))
        layout.addWidget(line("Check device labels and addresses before assignment. No cabling is assumed to be confirmed."))
        layout.addLayout(hbox(button("Confirm a device",lambda:self.open_page("devices")),
                               button("Review port plan",lambda:self.open_page("switch")),None))
        layout.addStretch()
        self.tabs.addTab(devices,"3   Equipment")
        ready=QWidget()
        layout=QVBoxLayout(ready)
        self.status=line()
        layout.addWidget(label("Recording and next steps","h2"))
        layout.addWidget(self.status)
        layout.addWidget(line("You can close the dashboard to the tray. Choose Stop recording or Exit completely from the tray to end collection."))
        layout.addLayout(hbox(button("Review site and permissions",lambda:self.open_page("settings")),
                              button("Verify paths",lambda:self.open_page("verification")),None))
        layout.addStretch()
        self.tabs.addTab(ready,"4   Recording")
        self.back=button("Back",lambda:self.tabs.setCurrentIndex(max(0,self.tabs.currentIndex()-1)))
        self.next=button("Continue",self.advance,"primary")
        b.addLayout(hbox(button("Open dashboard",self.finish,"ghost"),None,self.back,self.next))
        self.tabs.currentChanged.connect(self.progress)
        self.progress(0)
        self.refresh(v)

    def progress(self,n):
        self.back.setEnabled(n>0)
        self.next.setText("Finish" if n==3 else "Continue")

    def advance(self):
        if self.tabs.currentIndex()==3:
            self.finish()
        else:
            self.tabs.setCurrentIndex(self.tabs.currentIndex()+1)

    def open_page(self,page):
        self.finish()
        self.action("navigate",{"page":page})

    def finish(self):
        self.action("settings",{"onboarded":True})
        self.accept()

    def refresh(self,v):
        sys=v["system"]
        self.record.setText("Recording started   ·   "+duration(v["session_ms"])+"   ·   Local data only"
            if v["recording"] and not v["settings"]["external"] else
            "Recording started" if v["recording"] else "Waiting for recorder heartbeat. Setup never blocks collection.")
        paths=v["paths"]
        self.table1.fill([("Windows",sys["os"]),("Power",sys["power"]),
            *[(p,paths[p].get("description") or "Not detected") for p in PATHS],
            ("Current Wi-Fi",paths["Wi-Fi"].get("ssid") or "Unavailable"),
            ("Free space",mb(v["health"]["free"])),("Earlier recordings"," · ".join(sys["legacy"]) or "No known folder found"),
            ("Windows events", "Read-only access checked" if v["health"]["heartbeat"].get("components",{}).get("event_poll",{}).get("last_ok") else "Pending or restricted")])
        def reading(p,key):
            value = paths[p].get(key)
            if key == "dns":
                return ", ".join(value or []) or "—"
            if key.endswith("_ms") and value is not None:
                return metric(value," ms",2)
            return text(value)
        self.table2.fill([(name,*[reading(p,key) for p in PATHS]) for name,key in (
            ("State","verification"),("Address","address"),("Gateway","gateway"),("DNS servers","dns"),
            ("Source","source"),("Gateway reply","gateway_ms"),("Internet","internet_ms"),
            ("DNS reply","dns_ms"),("HTTPS","https"))])
        self.status.setText(v["summary"]["headline"]+"\n\n"+v["summary"]["action"]+
                            "\n\n"+"\n".join(v["summary"]["missing"][:4]))


class SettingsPage(Page):
    def __init__(self,action):
        super().__init__(action,"Settings","These controls configure VERA only. The recorder never edits network, DNS, routing or switch settings.")
        self.head.addWidget(button("Setup guide",lambda:action("setup",{})))
        self.head.addWidget(button("Apply settings",self.save,"primary"))
        self.loaded=False
        self.controls={}
        self.message=line()
        self.body.addWidget(self.message)
        first=self.section("Site and permitted checks","Only a matching site profile can receive restaurant device checks.")
        form=QFormLayout()
        form.setVerticalSpacing(10)
        form.setHorizontalSpacing(25)
        first.addLayout(form)
        def field(key,name,w):
            form.addRow(name,w)
            self.controls[key]=w
            return w
        field("site","Name",QLineEdit())
        field("expected_gateway","Expected IPv4 gateway",QLineEdit())
        field("expected_ssid","Expected Wi-Fi name (optional)",QLineEdit())
        field("site_confirmed","",QCheckBox("I have verified this site and gateway with the restaurant."))
        self.site_key=line()
        self.pins={}
        first.addWidget(self.site_key)
        first.addLayout(hbox(button("Remember this gateway",self.remember_network),
                              button("Clear matching rules",self.clear_network),None))
        field("external","",QCheckBox("Allow public DNS, TCP and HTTPS checks at this site"))
        field("ipv6","",QCheckBox("Include IPv6 transport checks when supported"))
        field("cloud_url","Approved ordering health URL",QLineEdit()).setPlaceholderText("Optional read-only HTTPS health endpoint, no keys or orders")
        field("cloud_status","Expected status",spin(200,299))
        first.addWidget(line("Public checks are opt-in. Leave the URL blank unless the ordering provider has approved a read-only health endpoint."))
        first.addLayout(hbox(None,button("Review paths",lambda:self.nav("verification")),
                              button("Confirm devices",lambda:self.nav("devices"))))
        physical=self.section("Confirmed physical connections","Tick only connections checked on site. Partial verification is fine.")
        from app.ui.topology import EDGES,NODE
        self.links={}
        grid=QGridLayout()
        for i,e in enumerate(EDGES):
            c=QCheckBox(NODE[e.a].title+"  →  "+NODE[e.b].title)
            self.links[e.id]=c
            grid.addWidget(c,i//2,i%2)
        physical.addLayout(grid)
        prefs=self.section("Recording and preferences")
        form=QFormLayout()
        prefs.addLayout(form)
        self.mode=combo(["Engineer","Manager"])
        self.lang=combo(["English","Bosanski · latinica"])
        form.addRow("Default view",self.mode)
        form.addRow("Reports and supported views",self.lang)
        field("trading_start","Opening hour",spin(0,23))
        field("trading_end","Closing hour",spin(1,24))
        field("merge_seconds","Merge related incidents (seconds)",spin(0,300))
        field("prevent_sleep","",QCheckBox("Prevent system sleep only while recording. Display may turn off."))
        field("startup","",QCheckBox("Start VERA in the tray after Windows sign-in"))
        field("automatic_reports","",QCheckBox("Generate scheduled reports locally in both languages"))
        prefs.addLayout(hbox(button("Start recording",lambda:action("start",{})),
                             button("Stop recording",lambda:action("stop",{})),
                             button("Pause / resume display",lambda:action("pause",{})),None,
                             button("Exit completely",lambda:action("quit",{}))))
        alert=self.section("Alerts and heartbeat","Delivery is opt-in. Public alerts use generic messages and timestamps only. A missed heartbeat can mean that the laptop is off.")
        form=QFormLayout()
        alert.addLayout(form)
        field("notify_local","",QCheckBox("Windows desktop notifications"))
        field("remote_enabled","",QCheckBox("Enable delivery to separately approved destinations"))
        self.severity=combo(["Confirmed failures and recovery","Also persistent degradation"])
        form.addRow("Severity",self.severity)
        field("cooldown","Cooldown (seconds)",spin(60,86400))
        field("quiet_start","Quiet hours from",spin(0,23))
        field("quiet_end","Until",spin(0,23))
        alert.addWidget(line("Equal hours disable quiet time. The optional heartbeat checks in every five minutes. Offline notices retry after reconnection."))
        alert.addLayout(hbox(*[button(channel,lambda ch=channel:action("channel",{"name":ch}))
                              for channel in alerts.CHANNELS],None))
        self.alert_status=line()
        alert.addWidget(self.alert_status)
        storage=self.section("Retention and backup","Days of local history. Keep minute and daily summaries at least as long as the underlying source window.")
        form=QFormLayout()
        storage.addLayout(form)
        for key,name,lo,hi in (("raw_days","Raw measurements",1,365),("minute_days","Minute aggregates",30,3650),
                ("summary_days","Daily summaries",365,36500),("incident_days","Incidents",30,36500),
                ("evidence_days","Protected incident windows",30,36500)):
            field(key,name,spin(lo,hi))
        storage.addLayout(hbox(button("Save private backup",lambda:action("backup",{})),
                               button("Restore to new file",lambda:action("restore",{})),None))
        self.body.addLayout(hbox(button("Reload saved values",self.reload),None,button("Apply settings",self.save,"primary")))

    def remember_network(self):
        """Pin only cached identities observed at the gateway the operator selected."""
        gateway=self.controls["expected_gateway"].text().strip()
        choices={}
        inputs=self.view["paths"]
        for path,name in (("Ethernet","ethernet_network"),("Wi-Fi","wifi_network")):
            p=inputs[path]
            if p.get("up") and p.get("gateway")==gateway and not p.get("vpn_active"):
                identity=p.get("gateway_identity")
                if identity:
                    choices[name]=identity
        if not choices:
            QMessageBox.information(self,"Gateway identity",
                "No matching gateway is available in the local Windows cache. Check the network "
                "and expected address, then retry. No active discovery is performed.")
            return
        self.pins.update(choices)
        if "wifi_network" in choices and inputs["Wi-Fi"].get("ssid"):
            self.controls["expected_ssid"].setText(inputs["Wi-Fi"]["ssid"])
        self.describe_pins("Pending · apply settings to save")

    def clear_network(self):
        self.pins=dict(ethernet_network="",wifi_network="")
        self.controls["expected_ssid"].clear()
        self.describe_pins("Pending · apply settings to save")

    def describe_pins(self,prefix="Cached gateway match"):
        enabled=[name for name,k in (("Ethernet","ethernet_network"),("Wi-Fi","wifi_network"))
                 if self.pins.get(k)]
        self.site_key.setText(prefix+"   ·   "+(", ".join(enabled) if enabled else "Address rules only")+
            "\nOptional extra protection when other locations use the same gateway address. "
            "Recheck this rule after router replacement.")

    def reload(self):
        cfg=self.view["settings"]
        self.pins={k:cfg[k] for k in ("ethernet_network","wifi_network")}
        self.describe_pins()
        for key,w in self.controls.items():
            if isinstance(w,QCheckBox):
                w.setChecked(cfg[key])
            elif isinstance(w,QSpinBox):
                w.setValue(cfg[key])
            else:
                w.setText(cfg[key])
        for key,w in self.links.items():
            w.setChecked(key in cfg["confirmed_links"])
        self.mode.setCurrentIndex(int(cfg["mode"]=="manager"))
        self.lang.setCurrentIndex(int(cfg["language"]=="bs"))
        self.severity.setCurrentIndex(int(cfg["severity"]=="warning"))
        self.loaded=True

    def save(self):
        cfg=self.view["settings"]
        mods=self.pins.copy()
        for key,w in self.controls.items():
            mods[key]=w.isChecked() if isinstance(w,QCheckBox) else w.value() if isinstance(w,QSpinBox) else w.text()
        mods.update(mode=("engineer","manager")[self.mode.currentIndex()],language=("en","bs")[self.lang.currentIndex()],
                    severity=("confirmed","warning")[self.severity.currentIndex()],
                    confirmed_links=[k for k,w in self.links.items() if w.isChecked()])
        try:
            validate({**cfg,**mods})
            if mods["external"] and not mods["site_confirmed"]:
                raise ValueError("Confirm the site before enabling public checks.")
        except ValueError as e:
            QMessageBox.warning(self,"Settings",str(e))
            return
        if mods["external"] and any(mods[k]!=cfg[k] for k in (
                "external","expected_gateway","expected_ssid","cloud_url","ipv6",
                "ethernet_network","wifi_network","site_confirmed")):
            if not ask(self,"Approve public checks",PUBLIC_DISCLOSURE):
                return
        if mods["startup"]!=cfg["startup"] and not ask(self,"Windows sign-in",
                "Change only the VERA NOC entry in this Windows account’s startup list?"):
            return
        if mods["remote_enabled"] and not cfg["remote_enabled"] and not ask(self,"External notifications",
                "Allow sending generic status messages to your separately approved destinations? Nothing is sent until a channel is configured."):
            return
        if any(mods[k]<cfg[k] for k in ("raw_days","minute_days","summary_days","incident_days","evidence_days")):
            if not ask(self,"Shorter retention","Older records beyond the new limits will expire during maintenance. Save a backup first if you need them. Apply shorter retention?"):
                return
        self.action("settings",mods)
        self.describe_pins()

    def refresh(self,v):
        super().refresh(v)
        if not self.loaded:
            self.reload()
        self.message.setText(v["summary"]["headline"]+"   ·   "+v["summary"]["action"])
        approved=", ".join(v.get("approvals",{})) or "None"
        self.alert_status.setText("Approved channels   "+approved+"   ·   Queue   "+
                                   str(len(v.get("alerts",{}).get("pending",[]))))


def channel_setup(parent,action,channel,view):
    approved=channel in view.get("approvals",{})
    dialog=QDialog(parent)
    dialog.setWindowTitle(channel+" · Protected settings")
    dialog.resize(500,340)
    b=QVBoxLayout(dialog)
    b.addWidget(label(channel+" approval","h2"))
    b.addWidget(line("Saved in Windows user-protected storage. Enter only an authorized destination. Existing secrets are never displayed."))
    form=QFormLayout()
    fields={}
    for field in alerts.FIELDS[channel]:
        w=QLineEdit()
        if field in ("Bot token","Password","Bearer token","HTTPS URL"):
            w.setEchoMode(QLineEdit.EchoMode.Password)
        fields[field]=w
        form.addRow(field,w)
    b.addLayout(form)
    if channel=="Email":
        b.addWidget(line("Use a TLS-enabled SMTP host on port 465."))
    confirm=QCheckBox("I authorize generic status and timestamp delivery to this destination.")
    b.addWidget(confirm)
    def save():
        try:
            payload=alerts.validate_channel(channel,{k:w.text() for k,w in fields.items()})
            if not confirm.isChecked():
                raise ValueError("Explicit destination approval is required.")
        except ValueError as e:
            QMessageBox.warning(dialog,"Check details",str(e))
            return
        action("approve",{"name":channel,"values":payload})
        dialog.accept()
    def revoke():
        action("approve",{"name":channel,"values":None})
        dialog.accept()
    revoke_btn=button("Revoke approval",revoke,"danger")
    revoke_btn.setVisible(approved)
    b.addLayout(hbox(revoke_btn,None,button("Cancel",dialog.reject),button("Save approval",save,"primary")))
    dialog.exec()
