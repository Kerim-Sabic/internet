"""Optional, consent-gated notifications. Only predefined messages leave this PC."""
from __future__ import annotations

import http.client
import json
import os
import re
import smtplib
import ssl
import time
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlsplit

from app.timeutil import DAY, MINUTE, local, midnight, stamp

CHANNELS=("Telegram","Email","Webhook","Heartbeat")
FIELDS={
    "Telegram":("Bot token","Chat ID"),
    "Email":("SMTP host","Username","Password","From","To"),
    "Webhook":("HTTPS URL","Bearer token"),
    "Heartbeat":("HTTPS URL","Bearer token"),
}
TEMPLATES={
    "opening":"An incident was confirmed. Review the evidence on site.",
    "warning":"Degraded service has persisted. Review recent observations.",
    "recovery":"Recovery was observed. Review the event timeline.",
    "monitor":"Recording is impaired. Restaurant availability is unknown.",
    "monitor_ok":"Monitoring resumed. Review the gap in the recording.",
    "daily":"The local daily monitoring summary is ready.",
    "heartbeat":"Recording service check-in.",
}
MAX_QUEUE=200


def validate_channel(channel, settings):
    if channel not in CHANNELS:
        raise ValueError("Unknown channel.")
    result={k:str(settings.get(k,"")).strip() for k in FIELDS[channel]}
    if any(not v or len(v)>1024 or any(ord(c)<32 for c in v) for v in result.values()):
        raise ValueError("Fill every field. Newlines and control characters are not allowed.")
    if channel in ("Webhook","Heartbeat"):
        u=urlsplit(result["HTTPS URL"])
        if (u.scheme!="https" or not u.hostname or u.username is not None or u.password is not None or
                u.port not in (None,443) or u.fragment or not u.hostname.isascii() or
                " " in result["HTTPS URL"]):
            raise ValueError("Use an approved HTTPS endpoint on port 443 without embedded login details.")
    if channel=="Email":
        if not re.fullmatch(r"[A-Za-z0-9.-]+",result["SMTP host"]):
            raise ValueError("Enter the domain of the SMTP server.")
        if not all(re.fullmatch(r"[^\s<>@,]+@[^\s<>@,]+\.[^\s<>@,]+",result[k]) for k in ("From","To")):
            raise ValueError("Use one email address for each field.")
    if channel=="Telegram":
        if not (re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+",result["Bot token"])
                and re.fullmatch(r"-?[0-9]+",result["Chat ID"])):
            raise ValueError("Check the bot token and numeric chat ID.")
    return result


def vault_path(root,channel):
    if channel not in CHANNELS:
        raise ValueError("Unknown channel")
    return root/("alert-"+channel.lower()+".bin")


def save_channel(root:Path,channel,values):
    import win32crypt
    data=json.dumps(validate_channel(channel,values),ensure_ascii=False).encode()
    protected=win32crypt.CryptProtectData(data,"VERA "+channel,None,None,None,1)
    dest=vault_path(root,channel)
    tmp=dest.with_suffix(".tmp")
    with tmp.open("wb") as f:
        f.write(protected)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp,dest)


def load_channel(root,channel):
    import win32crypt
    data=vault_path(root,channel).read_bytes()
    if len(data)>32768:
        raise ValueError("Invalid protected configuration.")
    description,plain=win32crypt.CryptUnprotectData(data,None,None,None,1)
    if description!="VERA "+channel:
        raise ValueError("Wrong protected settings.")
    return validate_channel(channel,json.loads(plain))


def post(url,payload,token=None):
    u=urlsplit(url)
    if u.scheme!="https" or u.port not in (None,443) or not u.hostname:
        raise ValueError("HTTPS required.")
    client=http.client.HTTPSConnection(u.hostname,443,timeout=6,context=ssl.create_default_context())
    headers={"Content-Type":"application/json","User-Agent":"VERA-NOC/1.0"}
    if token:
        headers["Authorization"]="Bearer "+token
    try:
        path=(u.path or "/")+("?"+u.query if u.query else "")
        client.request("POST",path,json.dumps(payload).encode(),headers)
        response=client.getresponse()
        if not 200<=response.status<300:
            raise RuntimeError("Notification destination rejected the message.")
        return response.read(8192)
    finally:
        client.close()


def deliver(root,channel,notice):
    cfg=load_channel(root,channel)
    kind=notice["type"]
    message="VERA NOC · "+stamp(notice["ts"])+"\n"+TEMPLATES[kind]
    if channel=="Telegram":
        data=post("https://api.telegram.org/bot"+cfg["Bot token"]+"/sendMessage",
                  {"chat_id":cfg["Chat ID"],"text":message})
        if json.loads(data).get("ok") is not True:
            raise RuntimeError("Telegram rejected delivery.")
    elif channel=="Email":
        mail=EmailMessage()
        mail["Subject"]="VERA NOC · "+kind.title()
        mail["From"],mail["To"]=cfg["From"],cfg["To"]
        mail.set_content(message)
        with smtplib.SMTP_SSL(cfg["SMTP host"],465,timeout=8,context=ssl.create_default_context()) as c:
            c.login(cfg["Username"],cfg["Password"])
            if c.send_message(mail):
                raise RuntimeError("SMTP delivery failed.")
    else:
        post(cfg["HTTPS URL"],{"service":"VERA NOC","event":kind,"utc_ms":notice["ts"]},
             cfg["Bearer token"])


def quiet(cfg,now):
    start,end=cfg["quiet_start"],cfg["quiet_end"]
    h=local(now).hour
    return start<=h<end if start<=end else h>=start or h<end


def transition(incident,now,warnings):
    status=incident.get("status","")
    monitoring = incident.get("domain") in ("monitoring", "power")
    if incident.get("end_ms") is not None and status=="RECOVERED":
        return "monitor_ok" if monitoring else "recovery"
    if status=="CONFIRMED FAILURE":
        return "monitor" if monitoring else "opening"
    if warnings and status=="DEGRADED" and now-incident["start_ms"]>=120000:
        return "warning"
    return None


def delivery_allowed(db, now):
    """Do not use the default route while the active network identity is uncertain."""
    cfg = db.settings()
    hb = db.get("heartbeat", {})
    if not (cfg["remote_enabled"] and cfg["site_confirmed"] and
            hb.get("status") == "recording" and hb.get("discovery_ok") and
            hb.get("session") and 0 <= now - hb.get("time_ms", 0) <= 6000):
        return False
    latest = {}
    for r in db.samples(now-6500, now+1, kind="link", limit=32):
        if r["details"].get("session") == hb["session"]:
            latest[r["path"]] = r
    active = [r for r in latest.values() if r["details"].get("up")]
    return bool(active and all(
        r["outcome"] == "SUCCESS" and r["details"].get("site") is True and
        r["details"].get("gateway") == cfg["expected_gateway"] and
        not r["details"].get("vpn_active") and not r["details"].get("virtual_default_route") and
        (not (pin := cfg["wifi_network" if r["path"]=="Wi-Fi" else "ethernet_network"])
         or pin == r["details"].get("gateway_identity")) and
        (r["path"] != "Wi-Fi" or not cfg["expected_ssid"] or
         r["details"].get("ssid") == cfg["expected_ssid"]) for r in active))


def process(db,now,send=None):
    """Run on a separate job worker, never in the recorder or GUI event loop."""
    live_delivery = send is None
    send=send or deliver
    cfg=db.settings()
    approved=db.get("alert_approvals",{})
    remote=[k for k in CHANNELS if approved.get(k) and cfg["remote_enabled"]]
    state=db.get("alerts",{})
    if not (remote or cfg["notify_local"]):
        if state.get("pending") or state.get("enabled"):
            db.set("alerts",{"enabled":False,"pending":[]})
        return
    since=state.get("since",now)
    pending=[n for n in state.get("pending",[]) if n["channel"] in remote and
             n["ts"]>=max(now-7*DAY,approved[n["channel"]])]
    seen={k:v for k,v in state.get("seen",{}).items() if v>now-7*DAY}
    dropped=state.get("dropped",0)
    notices=[]
    for record in db.records("incident",max(since-7*DAY,0),now+1,limit=300):
        i=record["data"]
        key=transition(i,now,cfg["severity"]=="warning")
        if not key:
            continue
        t=(i.get("end_ms") if key in ("recovery","monitor_ok") else i.get("confirmed_ms") or i["start_ms"])
        if t<since:
            continue
        notices.append((i["id"]+":"+key, key, t))
    if state.get("day",midnight(now)) < midnight(now):
        notices.append((str(midnight(now))+":daily","daily",midnight(now)))
    cooldown=state.get("last",{})
    for unique,kind,t in notices:
        if unique in seen:
            continue
        seen[unique]=now
        if now-cooldown.get(kind,0)<cfg["cooldown"]*1000:
            continue
        cooldown[kind]=now
        if cfg["notify_local"] and not quiet(cfg,now):
            db.set("toast",{"type":kind,"ts":now})
        for channel in remote:
            if channel!="Heartbeat" and t>=approved[channel]:
                pending.append(dict(channel=channel,type=kind,ts=t,attempt=0,retry=now))
    if len(pending)>MAX_QUEUE:
        dropped+=len(pending)-MAX_QUEUE
        pending=pending[-MAX_QUEUE:]
    on_site = delivery_allowed(db, now)
    errors={}
    last_sent=state.get("last_sent",{})
    if on_site:
        ready=[] if quiet(cfg,now) else [n for n in pending if n["retry"]<=now][:4]
        if "Heartbeat" in remote and now-last_sent.get("Heartbeat",0)>=300000:
            ready.append(dict(channel="Heartbeat",type="heartbeat",ts=now))
        for n in ready:
            channel=n["channel"]
            fresh_now = time.time_ns() // 1_000_000 if live_delivery else now
            if (not delivery_allowed(db, fresh_now) or
                    db.get("alert_approvals",{}).get(channel)!=approved.get(channel)):
                continue
            try:
                send(db.path.parent,channel,n)
                if n in pending:
                    pending.remove(n)
                last_sent[channel]=now
            except Exception as e:
                # URL, token and service response are never logged.
                errors[channel]=type(e).__name__
                if n in pending:
                    n["attempt"]+=1
                    n["retry"]=now+min(3600,60*(2**min(n["attempt"],6)))*1000
    db.set("alerts",dict(enabled=True,since=since,pending=pending,seen=seen,last=cooldown,
                         day=midnight(now),last_sent=last_sent,errors=errors,dropped=dropped,
                         checked_ms=now,onsite=bool(on_site)))
