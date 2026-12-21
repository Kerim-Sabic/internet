"""Human-readable component health with explicit inactive and restricted states."""
from __future__ import annotations

from app.timeutil import duration,stamp,utc_ms
from app.ui.common import Page, Table, line, button, hbox, metric, mb, show_details
from app.ui.theme import label


class HealthPage(Page):
    def __init__(self,action):
        super().__init__(action,"Monitoring health","Monitor the laptop, recording process and data quality separately from restaurant connectivity.")
        self.head.addWidget(button("Run self-test",lambda:action("diagnostics",{}),"primary"))
        self.head.addWidget(button("Support bundle",lambda:action("export",{"fmt":"zip","report":"technical"})))
        self.status=line()
        self.body.addWidget(self.status)
        area=self.section("Collector status","The last successful execution is shown even if an earlier error has been retained.")
        self.components=Table(["Component","Status","Last success","Last error","Queue","Restarts","Coverage¹"],316)
        area.addWidget(self.components)
        area.addWidget(line("¹ Collector execution coverage is the share of runs without measurement errors. It is separate from network uptime."))
        row=hbox()
        self.body.addLayout(row)
        from app.ui.common import panel
        for key,name in (("host","Monitoring computer"),("disk","Storage and recorder")):
            frame,card=panel(name)
            q=Table(["Property","Reading"],294,1)
            setattr(self,key,q)
            card.addWidget(q)
            row.addWidget(frame,1)
        area=self.section("Self-test","Uses isolated offline data. It never interrupts restaurant equipment.")
        self.checks=Table(["Component","Result","Elapsed","Error"],190)
        area.addWidget(self.checks)
        area.addLayout(hbox(None,button("Check database integrity",lambda:action("integrity",{})),
                              button("Open raw data",lambda:self.nav("raw"))))
        area=self.section("Recorder and Windows events")
        self.events=Table(["Time","Source","Event"],225,2)
        self.events.cellDoubleClicked.connect(lambda i,c:show_details(self,"Event",self.events.payload(i)))
        area.addWidget(self.events)

    def refresh(self,v):
        super().refresh(v)
        h=v["health"]
        b=h["heartbeat"]
        comp=b.get("components",{})
        state="Recording" if v["recording"] else ("Low storage" if b.get("status")=="low_storage" else "Inactive")
        error=b.get("last_error") or "No recorder error reported"
        self.status.setText(f"{state}    ·    {error}    ·    Local data folder    {v['system']['root']}")
        host=next((r["details"] for r in reversed(v["raw"]) if r["kind"]=="health"),{})
        windows=v["events"]
        rows=[]
        def add(label,key=None,ok=None,status=None,err="",q=None,restart=None):
            c=comp.get(key,{})
            ok=ok or c.get("last_ok")
            last_err=c.get("last_error_ms",0)
            current=status or ("Inactive" if not v["recording"] else
                "Restricted" if last_err and last_err>=(ok or 0) else "Running" if ok else "Waiting")
            coverage=100*(1-c.get("errors",0)/c["runs"]) if c.get("runs") else None
            rows.append((label,current,stamp(ok,"%d %b %H:%M:%S"),
                         err or c.get("last_error") or "—",q,restart,metric(coverage,"%")))
        add("Monitoring engine",ok=b.get("time_ms"),status=state,q=b.get("pending"),restart=v.get("restarts",0))
        add("Interface discovery","interfaces")
        add("Ethernet counters","counters",status=None if v["paths"]["Ethernet"].get("up") else "Waiting for link")
        add("Wi-Fi collector","wifi",status=None if v["paths"]["Wi-Fi"].get("up") else "Waiting for link")
        add("Gateway echo","gateway")
        add("Route validation","route")
        for k,caption in (("tcp","Direct TCP"),("dns","DNS transactions"),("system_dns","Windows resolver"),("https","Secure web checks")):
            add(caption,k,status="Off" if not v["settings"]["external"] else "Waiting for site" if not v["onsite"] else None)
        add("Database writer",ok=b.get("last_commit_ms"),q=b.get("queue"),err=b.get("last_error",""),status=state)
        add("Incident analysis",ok=b.get("analysis_ms"),err="Analysis errors" if b.get("analysis_errors") else "",
            status="Unavailable" if not b.get("analysis_ms") else None)
        jobs=v.get("jobs",{})
        add("Local reports",ok=jobs.get("last_ok"),err=jobs.get("error",""),q=jobs.get("queued"),
            status="Error" if jobs.get("error") else "Scheduled" if v["settings"]["automatic_reports"] else "Manual")
        for kind,name in (("switch","TL-SG105E"),("router","HG8247U")):
            add(name,status="Imported" if v[kind] else "Manual only",ok=v[kind][0]["ts_ms"] if v[kind] else None)
        add("Windows events","event_poll")
        alerts=v.get("alerts",{})
        add("Notifications",ok=alerts.get("checked_ms"),q=len(alerts.get("pending",[])),
            status="Enabled" if alerts.get("enabled") else "Off",err=", ".join(alerts.get("errors",{}).values()))
        self.components.fill(rows)
        timed=[r for r in v["raw"] if r["kind"] in ("gateway","tcp","dns","device","https")]
        lag=max([r["delay_ms"] for r in timed],default=None)
        self.host.fill([("Windows",v["system"]["os"]),("CPU",metric(host.get("cpu"),"%")),
            ("Memory",metric(host.get("memory"),"%")),("Recorder memory",mb(host.get("process_rss"))),
            ("Disk used",metric(host.get("disk_percent"),"%")),("Battery",metric(host.get("battery"),"%")),
            ("AC power",host.get("ac")),("Sleep prevention",b.get("sleep_prevention")),
            ("Peak start delay · 90 s",metric(lag," ms")),("Enhanced sampling",b.get("enhanced")),
            ("Optional retries deferred",b.get("deferred_rounds"))])
        self.disk.fill([("Database + WAL",mb(h["size"])),("Free space",mb(h["free"])),
            ("Measured growth / day",mb(h["daily_bytes"])),("Estimated days left",metric(h["days_left"],"",0)),
            ("Oldest sample",stamp(h["oldest_ms"])),("Latest sample",stamp(h["latest_ms"])),
            ("Latest commit",stamp(b.get("last_commit_ms"))),("Write duration",metric(b.get("write_ms")," ms",2)),
            ("Session losses",b.get("lost")),("Write errors",b.get("errors"))])
        self.checks.fill([(d["name"],"Passed" if d["ok"] else "Failed",metric(d["ms"]," ms",0),
                         d.get("error") or "—") for d in v.get("support",[])],empty="No offline self-test has run in this profile.")
        self.events.fill([(stamp(r["ts_ms"]),r["data"].get("provider") or r["data"].get("path","Recorder"),
                          str(r["data"].get("category","Event")).replace("_"," ").capitalize())
                         for r in windows],windows,"No recent monitor or Windows events.")
