"""Engineering views for path evidence, DNS, HTTPS and selected raw observations."""
from __future__ import annotations

import json
from collections import Counter, defaultdict

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QGridLayout, QLineEdit, QPlainTextEdit,
                               QTableWidget, QVBoxLayout, QWidget)

from app.history import combine, ratio
from app.model import PATHS
from app.timeutil import MINUTE, stamp, duration
from app.ui.common import (button, combo, copy, hbox, line, metric, Page, panel,
                           show_details, Table, text)
from app.ui.theme import font, label


def find(v,kind,path=None):
    return [r for r in v["latest"] if r["kind"]==kind and (path is None or r["path"]==path)]


def last(v,kind,path=None):
    r=find(v,kind,path)
    return max(r,key=lambda r:r["requested_ms"]) if r else {}


def display_state(key):
    return str(key or "Not measured").replace("_"," ").capitalize()


def values(rows):
    return [(k,text(v)) for k,v in rows]


class PathPage(Page):
    def __init__(self,action,path):
        self.path=path
        wireless=path=="Wi-Fi"
        super().__init__(action, "Wireless connection" if wireless else "Ethernet connection",
            "Association quality, access point and external reachability are independent observations."
            if wireless else "These values describe the monitoring computer’s own link. The Huawei uplink and the POS have separate ports.")
        self.head.addWidget(button("Verify path",lambda:self.nav("verification")))
        self.head.addWidget(button("Raw observations",lambda:self.nav("raw")))
        self.banner=line()
        self.body.addWidget(self.banner)
        h=hbox()
        self.body.addLayout(h)
        for title,name in (("Adapter and local route","physical"),("Connection evidence","quality")):
            frame,b=panel(title)
            table=Table(("Property","Observation"),296,1)
            setattr(self,name,table)
            b.addWidget(table)
            h.addWidget(frame,1)
        area=self.section("Radio telemetry" if wireless else "Local interface counters")
        self.more=Table(["Measure","Last observation","How to read it"],215,2)
        area.addWidget(self.more)
        self.info=line()
        area.addWidget(self.info)
        events=self.section("Connection changes and driver events")
        self.events=Table(["Sarajevo time","Source","Event"],165,2)
        self.events.cellDoubleClicked.connect(lambda r,c:show_details(self,"Event evidence",self.events.payload(r)))
        events.addWidget(self.events)
        if wireless:
            area=self.section("Access point history","Grouped by the most recent associated BSSID. A correlation does not measure radio interference.")
            self.ap=Table(["Access point","Samples","Signal range","Gateway timeouts","External failures","DNS failures"],185)
            area.addWidget(self.ap)
            area.addLayout(hbox(None,button("Review last 6 hours",self.by_ap)))
        else:
            area=self.section("Separate physical links","A gigabit dock does not prove the speed of a different switch port.")
            self.links=Table(["Path","Evidence source","Link speed","Status"],147,0)
            area.addWidget(self.links)
            area.addLayout(hbox(None,button("Review switch counters",lambda:self.nav("switch"))))

    def by_ap(self):
        def load(db):
            now=self.view["now_ms"]
            result=defaultdict(lambda:{"samples":0,"quality":[],"gateway":0,"internet":0,"dns":0})
            prev=None
            for r in db.iter_samples(now-360*MINUTE,now,path="Wi-Fi"):
                when=r["requested_ms"]
                d=r["details"]
                if r["kind"]=="wifi" and d.get("bssid") and r["outcome"]=="SUCCESS":
                    prev=when,d["bssid"],r["generation"],d.get("session")
                    bucket=result[d["bssid"]]
                    bucket["samples"]+=1
                    if isinstance(d.get("quality"),(int,float)):
                        bucket["quality"].append(d["quality"])
                elif (prev and when-prev[0]<=7000 and (r["generation"],d.get("session"))==prev[2:]
                      and r["kind"] in ("gateway","internet","dns") and r["baseline"]
                      and r["outcome"] in ("TIMEOUT","DNS_FAILURE","NETWORK_UNREACHABLE")):
                    result[prev[1]][r["kind"]]+=1
            return [(k,v["samples"], (f'{min(v["quality"])}–{max(v["quality"])}%' if v["quality"] else "—"),
                     v["gateway"],v["internet"],v["dns"]) for k,v in result.items()]
        self.action("work",{"fn":load,"then":lambda rows:self.ap.fill(rows,empty="No BSSID telemetry recorded.")})

    def refresh(self,v):
        super().refresh(v)
        p=v["paths"][self.path]
        wireless=self.path=="Wi-Fi"
        d=p.get("details",{})
        wifi=last(v,"wifi",self.path).get("details",{})
        c=last(v,"counters",self.path)
        stat=c.get("details",{})
        reason=("No wireless adapter is currently exposed by Windows. VERA will reconnect automatically."
                if wireless else "Connect the dock and cable. The recorder will revalidate automatically.")
        if p.get("up"):
            reason=("The active network differs from the configured restaurant. Local evidence is isolated."
                    if p["verification"]=="WRONG_NETWORK" else
                    "The link is up. Full verification requires the bound route and effective source for each transaction.")
        if not v["recording"]:
            reason="Recording is inactive. Last-known settings below are historical."
        self.banner.setText(reason)
        self.physical.fill(values([
            ("Windows adapter",d.get("description")),("Alias",d.get("name")),("Interface index",d.get("index") or None),
            ("Link","Up" if p["up"] else "Unavailable"),("Local IPv4",d.get("address")),
            ("Gateway",d.get("gateway")),("DNS servers",", ".join(d.get("dns") or [])),
            ("Link speed",metric(d.get("speed_mbps")," Mbps",0)),("Duplex",stat.get("duplex")),
            ("Adapter ID",d.get("guid")),("IPv6",", ".join(d.get("ipv6") or []))]))
        self.quality.fill(values([
            ("Verification",p.get("verification")),("Last gateway echo",metric(p.get("gateway_ms")," ms")),
            ("Direct TCP",metric(p.get("internet_ms")," ms")),("Echo loss",metric(p.get("loss"),"%",2)),
            ("DNS",metric(p.get("dns_ms")," ms")),("HTTPS",p.get("https")),
            ("Observed availability",metric(p.get("availability"),"%",3)),
            ("Internet coverage",metric(p.get("coverage"),"%",2)),("Unobserved time",duration(p.get("unknown_ms"))),
            ("External down",duration(p.get("down_ms")) if p.get("observed_ms") else None)]))
        if wireless:
            self.more.fill([
                ("Network name",wifi.get("ssid") or d.get("ssid"),"Current SSID"),
                ("Access point",wifi.get("bssid") or d.get("bssid"),"Most recently associated BSSID"),
                ("Quality",metric(wifi.get("quality"),"%",0),"Windows signal quality"),
                ("RSSI",metric(wifi.get("rssi_dbm")," dBm",0),"Only when the driver reports a reading"),
                ("Band / channel",f'{text(wifi.get("band"))} / {text(wifi.get("channel"))}',"Connected radio, no active scans"),
                ("Channel width",metric(wifi.get("width_mhz")," MHz",0),"Only if exposed by the radio"),
                ("Protocol",wifi.get("protocol"),"Negotiated radio protocol"),
                ("Receive / transmit",metric(wifi.get("rx_mbps")," Mbps")+" / "+metric(wifi.get("tx_mbps")," Mbps"),
                 "Negotiated rates, not throughput")])
            self.info.setText(text(wifi.get("error") or "Some Windows configurations limit Wi-Fi telemetry. VERA does not change location or auditing permissions."))
            if not self.ap.rowCount():
                self.ap.fill([],empty="Run the six-hour comparison when Wi-Fi data is available.")
        else:
            self.more.fill([("Received / sent bytes",text(stat.get("rx_bytes"))+" / "+text(stat.get("tx_bytes")),"Cumulative, current adapter"),
                ("Receive / transmit rate",metric(stat.get("rx_mbps")," Mbps")+" / "+metric(stat.get("tx_mbps")," Mbps"),"Measured laptop traffic only"),
                ("Packets received / sent",text(stat.get("rx_packets"))+" / "+text(stat.get("tx_packets")),"Not restaurant-wide traffic"),
                ("Receive / send errors",text(stat.get("rx_errors"))+" / "+text(stat.get("tx_errors")),"Interface errors, no CRC attribution"),
                ("Discards in / out",text(stat.get("rx_discards"))+" / "+text(stat.get("tx_discards")),"Windows interface counters"),
                ("Delta status",stat.get("delta_state"),"Reset and missing baselines suppress deltas")])
            self.info.setText("Last observation   "+stamp(c.get("finished_ms")))
            switch=v["switch"][0] if v["switch"] else None
            ports={r.get("port"):r for r in switch["data"].get("ports",[])} if switch else {}
            links=[("Laptop NIC",d.get("name") or "Windows",metric(d.get("speed_mbps")," Mbps",0),
                    "Link up" if p["up"] else "Unknown")]
            for n,name in ((1,"Uplink · 25 m planned"),(2,"POS · 0.5 m planned"),(3,"Dock · 0.5 m planned")):
                port=ports.get(n,{})
                links.append((name,"Port "+str(n)+" · "+stamp(switch["ts_ms"] if port else None),
                              metric(port.get("speed_mbps")," Mbps",0),text(port.get("link"))+" (snapshot)" if port else "No reading"))
            self.links.fill(links)
        events=[r for r in v["events"] if r["data"].get("path") in (None,self.path,"System")]
        self.events.fill([(stamp(r["ts_ms"]),r["data"].get("provider",r["data"].get("path","Recorder")),
                           display_state(r["data"].get("category"))) for r in events],events,"No relevant events recorded.")


class VerificationPage(Page):
    def __init__(self,action):
        super().__init__(action,"Interface verification","Each socket must pass source selection, interface binding, route and effective address checks. A source-selected echo cannot prove physical egress.")
        self.head.addWidget(button("Probe settings",lambda:self.nav("settings")))
        self.banner=line()
        self.body.addWidget(self.banner)
        area=self.section("Evidence by path")
        self.evidence=Table(["Check","Ethernet","Wi-Fi"],365,1)
        from PySide6.QtWidgets import QHeaderView
        self.evidence.horizontalHeader().setSectionResizeMode(2,QHeaderView.ResizeMode.Stretch)
        area.addWidget(self.evidence)
        area=self.section("Latest route and socket evidence","Open an observation to inspect exact socket evidence and timing. A route lookup does not transmit a packet.")
        self.samples=Table(["Time","Path","Check","Source","Index","Target","Verification","Result"],215,5)
        self.samples.cellDoubleClicked.connect(lambda r,c:show_details(self,"Bound transaction",self.samples.payload(r)))
        area.addWidget(self.samples)
        area.addLayout(hbox(None,button("Inspect raw data",lambda:self.nav("raw"))))

    def refresh(self,v):
        super().refresh(v)
        self.banner.setText("Distinct source and interface evidence was observed on both paths." if v["dual"] else
                            "Dual-interface verification pending. No independent wired / wireless conclusion is available.")
        def facts(path):
            p=v["paths"][path]
            d=p.get("details",{})
            route_record = last(v,"route",path)
            route = route_record.get("details",{})
            if (not p.get("up") or route_record.get("generation")!=p.get("generation") or
                    route.get("session")!=d.get("session") or
                    not 0<=v["now_ms"]-route_record.get("finished_ms",0)<=70000):
                route = {}
            expected=v["settings"].get("wifi_network" if path=="Wi-Fi" else "ethernet_network")
            identity=d.get("gateway_identity")
            match=("Not saved" if not expected else "Waiting for Windows" if not identity else
                   "Match" if identity==expected else "Different gateway")
            return [p.get("verification"),d.get("description"),d.get("index") or None,d.get("guid"),
                    d.get("address"),d.get("gateway"),p.get("source"),
                    route.get("index"),route.get("source"),route.get("reason"),
                    None if "vpn_active" not in d else ("Possible interference" if d["vpn_active"] else "No indication"),
                    "Not proven" if not p.get("independent_evidence") else "Bound transaction",
                    d.get("profile") or d.get("ssid"),d.get("dhcp"),d.get("dhcp_server"),
                    match,d.get("gateway_identity_status")]
        self.evidence.fill([(k,text(a),text(b)) for k,a,b in zip(
            ["Current status","Adapter","Windows index","Adapter GUID","Assigned source","Default gateway",
             "Effective socket source","Route index","Route source","Route decision","VPN evidence",
             "Transport evidence","Profile or SSID","DHCP","DHCP server","Saved gateway match",
             "Gateway cache"],facts("Ethernet"),facts("Wi-Fi"))])
        samples=[r for r in v["latest"] if r["kind"] in ("tcp","tcp6","https","dns","route","gateway")]
        self.samples.fill([(stamp(r["started_ms"],"%H:%M:%S"),r["path"],r["kind"].upper(),
             r["details"].get("source"),r["details"].get("index"),r["target"],r["verification"],r["outcome"])
             for r in samples],samples,"Waiting for a valid route or an approved check.")


class DNSPage(Page):
    def __init__(self,action):
        super().__init__(action,"DNS and application checks",
             "Direct DNS transactions use bound sockets. The Windows resolver can return cached results and is never counted as a separate path.")
        self.head.addWidget(button("Review settings",lambda:self.nav("settings")))
        self.banner=line()
        self.body.addWidget(self.banner)
        self.tables={}
        for key,title,columns,hint in (
            ("current","Resolver transactions",["Path","Resolver","Role","Question","Type","Code","TTL","Time","Transport","Result"],
             "Double-click to see transaction validation, answers, rejection or TCP fallback."),
            ("history","Comparison over the selected interval",["Path","Endpoint","Check","Samples","Replies","Unknown","Success","Mean","Peak"],
             "Unvalidated targets are excluded from failure percentages."),
            ("web","HTTPS verification",["Path","Provider","DNS","TCP","TLS","First byte","Total","Status","Result"],
             "Certificate and hostname checks are mandatory. Unexpected redirects are not followed.")):
            b=self.section(title,hint)
            table=Table(columns,192,1)
            table.cellDoubleClicked.connect(lambda r,c,t=table:show_details(self,"Transaction evidence",t.payload(r)))
            b.addWidget(table)
            self.tables[key]=table

    def refresh(self,v):
        super().refresh(v)
        self.banner.setText("Public tests are disabled. Approve checks at the restaurant to establish a baseline." if not v["settings"]["external"] else
            "Off the expected network. Public checks are suspended." if not v["onsite"] else
            "Direct and cached resolution are recorded separately. Compare failed queries with direct internet connectivity.")
        rows=find(v,"dns")+find(v,"system_dns")
        tx=[]
        for r in rows:
            d=r["details"]
            tx.append((r["path"],r["target"],", ".join(d.get("roles",[])) or "System",
                d.get("domain"),d.get("qtype"),d.get("rcode"),d.get("ttl"),metric(r["latency_ms"]," ms"),
                "Windows" if r["kind"]=="system_dns" else "TCP" if d.get("tcp_fallback") else "UDP",r["outcome"]))
        self.tables["current"].fill(tx,rows,"No resolver samples in the last 90 seconds.")
        history=[r for r in v["totals"] if r["kind"] in ("dns","system_dns","https")]
        self.tables["history"].fill([(r["path"],r["target"],r["kind"],r["n"],r["ok"],r["missing"],
                    metric(ratio(r["ok"],r["ok"]+r["failed"]),"%"),
                    metric(r["latency_sum"]/r["latency_count"] if r["latency_count"] else None," ms"),
                    metric(r["latency_max"]," ms")) for r in history],history)
        web=find(v,"https")
        self.tables["web"].fill([(r["path"],r["target"],*[metric(r["details"].get(k)," ms")
            for k in ("dns_ms","tcp_ms","tls_ms","ttfb_ms")],metric(r["elapsed_ms"]," ms"),
            r["details"].get("status"),r["outcome"]) for r in web],web,"No recent HTTPS results.")


class RawPage(Page):
    def __init__(self,action):
        super().__init__(action,"Observation inspector","Select a row for actual scheduling, source, route and protocol evidence. Copy and raw CSV include private local details.")
        self.head.addWidget(button("Export filtered CSV",self.export))
        self.head.addWidget(button("Copy evidence",lambda:copy(self.detail.toPlainText())))
        self.path=combo(["All paths",*PATHS,"System"])
        self.kind=combo(["All checks","link","gateway","tcp","tcp6","internet","service","dns","system_dns",
                         "https","device","wifi","counters","event","event_poll","route","health","gap","switch","router"])
        self.search=QLineEdit()
        self.search.setPlaceholderText("Target, result or verification")
        self.failures=QCheckBox("Non-success")
        self.body.addLayout(hbox(self.path,self.kind,self.search,self.failures,
                               button("Load time range",self.load),button("Live",self.live)))
        self.info=line()
        self.body.addWidget(self.info)
        self.table=Table(["Sarajevo time","Path","Check","Target","Result","Verification","RTT ms","Delay ms","Total ms"],302,3)
        self.table.setSortingEnabled(True)
        self.table.sortItems(0,Qt.SortOrder.DescendingOrder)
        self.table.itemSelectionChanged.connect(self.inspect)
        self.body.addWidget(self.table)
        self.detail=QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setFont(font(12,mono=True))
        self.detail.setMinimumHeight(220)
        self.body.addWidget(self.detail)
        self.snapshot=None
        self.selected=[]
        for q in (self.path,self.kind):
            q.currentIndexChanged.connect(self.draw)
        self.search.textChanged.connect(self.draw)
        self.failures.toggled.connect(self.draw)

    def load(self):
        v=self.view
        self.action("work",{"fn":lambda db:db.samples(v["start_ms"],v["end_ms"],limit=5000),
                            "then":self.loaded,"label":"Loading raw evidence"})

    def loaded(self,data):
        self.snapshot=data
        self.draw()

    def live(self):
        self.snapshot=None
        self.draw()

    def draw(self,*_):
        source=self.view.get("raw",[]) if self.snapshot is None else self.snapshot
        pattern=self.search.text().strip().casefold()
        rows=[r for r in reversed(source)
              if (not self.path.currentIndex() or self.path.currentText()==r["path"])
              and (not self.kind.currentIndex() or self.kind.currentText()==r["kind"])
              and (not self.failures.isChecked() or r["outcome"]!="SUCCESS")
              and pattern in (r["outcome"]+" "+r["target"]+" "+r["verification"]).casefold()]
        self.selected=rows
        self.info.setText(("Live · last 90 seconds" if self.snapshot is None else "Snapshot · latest 5,000 observations in range")
                          + f"    /    {len(rows):,} matches    /    Showing {min(500,len(rows)):,}")
        shown=rows[:500]
        self.table.fill([(stamp(r["started_ms"],"%Y-%m-%d %H:%M:%S.")+f'{r["started_ms"]%1000:03d}',
                          r["path"],r["kind"],r["target"],r["outcome"],r["verification"],
                          r["latency_ms"],r["delay_ms"],r["elapsed_ms"]) for r in shown],shown)
        if shown and self.table.currentRow()<0:
            self.table.selectRow(0)
        self.inspect()

    def inspect(self):
        row=self.table.payload()
        self.detail.setPlainText(text(row) if row else "No observation selected.")

    def export(self):
        self.action("csv",{"rows":self.selected})

    def refresh(self,v):
        super().refresh(v)
        if self.snapshot is None:
            self.draw()
