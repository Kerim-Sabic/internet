"""Read models, decimated series and interval metrics for the Qt dashboard."""
from __future__ import annotations

import math
from collections import defaultdict, deque
from statistics import median

from .model import PATHS, UNKNOWN
from .policy import ACTIVE_STATES, independent
from .storage import empty_rollup, reduce_row, summarize
from .timeutil import DAY, MINUTE, local

METRICS = ("gateway","tcp","dns","loss","signal","throughput")


def ratio(n, denom):
    return min(100.0, max(0.0, n * 100 / denom)) if denom else None


def measured(values):
    return median(values) if values else None


def new_series():
    return {k:{p:[] for p in PATHS} for k in METRICS}


def add_point(line, t, v, cadence=MINUTE):
    if line and t-line[-1][0] > cadence*1.65 and line[-1][1] is not None:
        line.append((line[-1][0]+cadence,None))
    if not line or line[-1]!=(t,v):
        line.append((t,v))


def raw_series(rows):
    series = new_series()
    endpoints = defaultdict(dict)
    last = {}
    for r in rows:
        k,p,t = r["kind"],r["path"],r["requested_ms"]
        if p not in PATHS:
            continue
        d = r["details"]
        delta = r["interval_ms"]
        site_ineligible = (d.get("site") is False or
            d.get("site_state") in ("WRONG_NETWORK","VPN_INTERFERENCE") or
            r["verification"] in ("WRONG_NETWORK","VPN_INTERFERENCE"))
        ok = r["outcome"] in ("SUCCESS","LATE_RESPONSE")
        if k in ("tcp","internet","dns","https","device","gateway"):
            ok = ok and not site_ineligible
            if k not in ("gateway","device"):
                ok = ok and r["verification"]=="VERIFIED"
        val = r["latency_ms"] if ok else None
        if k in ("tcp","dns","gateway","https","device"):
            add_point(endpoints[k].setdefault(r["target"],{}).setdefault(p,[]),t,val,delta)
        target = {"internet":"tcp","gateway":"gateway","dns":"dns",
                  "counters":"throughput","wifi":"signal"}.get(k)
        if not target:
            continue
        if target=="signal":
            val = d.get("quality") if ok else None
        if target=="throughput":
            val = (d["rx_mbps"]+d["tx_mbps"] if ok and
                   all(isinstance(d.get(q),(int,float)) for q in ("rx_mbps","tx_mbps")) else None)
        if k=="gateway":
            loss = (0.0 if ok else 100.0 if r["outcome"]=="TIMEOUT" and r["baseline"]
                    and not site_ineligible and r["verification"] in ("VERIFIED","PARTIALLY_VERIFIED") else None)
            add_point(series["loss"][p],t,loss,delta)
        if k=="dns":
            # One median per aligned query round. Per-resolver failures remain separate.
            key = p,d.get("epoch_ms",t)
            last.setdefault(key,[])
            if val is not None:
                last[key].append(val)
            continue
        add_point(series[target][p],t,val,delta)
    for (p,t),values in sorted(last.items()):
        add_point(series["dns"][p],t,measured(values),5000)
    return series,dict(endpoints)


def totals(items):
    result = {}
    for r in items:
        key = (r["path"],r["kind"],r["target"])
        if key not in result:
            result[key] = empty_rollup(key,0)
        reduce_row(result[key],r)
    return result


def combine(rows, kind, path=None):
    out = empty_rollup((path or "",kind,""),0)
    for r in rows:
        if r["kind"]==kind and (path is None or r["path"]==path):
            reduce_row(out,r)
    return out


def percentages(rows, length, path):
    key = "service" if path is None else "internet"
    r = combine(rows,key,path)
    if path is None and not r["n"]:
        candidates = [combine(rows,"internet",p) for p in PATHS]
        present = [c for c in candidates if c["n"]]
        if len(present)==1:
            r = present[0]
    g = combine(rows,"gateway",path)
    return dict(availability=ratio(r["up_ms"],r["observed_ms"]),
                coverage=ratio(r["observed_ms"],length),
                unknown_ms=max(0,length-r["observed_ms"]), observed_ms=r["observed_ms"],
                down_ms=r["down_ms"], loss=ratio(g["timeouts"],g["loss_n"]))


def envelope(items, cadence=MINUTE):
    """Convert summary rows to actual extrema with their source timestamps."""
    series = new_series()
    endpoints = defaultdict(dict)
    for r in items:
        k,p,t = r["kind"],r["path"],r["minute_ms"]
        if p not in PATHS:
            continue
        if k=="gateway":
            add_point(series["loss"][p],t,ratio(r["timeouts"],r["loss_n"]),cadence)
        label = {"gateway":"gateway","internet":"tcp","dns":"dns",
                 "counters":"throughput","wifi":"signal"}.get(k)
        if not label and k not in ("tcp","https","device"):
            continue
        points = []
        if k in ("wifi","counters"):
            for field in ("low","high"):
                if field in r:
                    v,ts = r[field]
                    points.append((ts,v))
        elif r["latency_count"]:
            for field in ("latency_min","latency_max"):
                points.append((r.get(field+"_ms") or t,r[field]))
        lines = []
        if label:
            lines.append(series[label][p])
        if k in ("tcp","https","device","dns","gateway"):
            lines.append(endpoints[k].setdefault(r["target"],{}).setdefault(p,[]))
        for line in lines:
            sequence = points + [(ts,None) for ts in r.get("breaks",[])]
            if not sequence:
                sequence = [(t,None)]
            for ts,v in sorted(sequence,key=lambda x:x[0]):
                add_point(line,ts,v,cadence*1.5)
    for line in (line for group in series.values() for line in group.values()):
        line.sort(key=lambda a:a[0])
    return series,dict(endpoints)


def heat_add(heat, r):
    kind = r["kind"]
    if kind not in ("dns","internet","service","gateway","wifi"):
        return
    day = local(r["minute_ms"])
    keys = []
    if kind=="dns":
        keys.append("DNS failures")
    elif kind=="internet":
        keys.append(r["path"])
    elif kind=="service":
        keys.extend(("Internet", "Daily reliability"))
    elif kind=="gateway":
        keys.append("Gateway")
    elif kind=="wifi" and r.get("bssid"):
        keys.append("AP · "+r["bssid"])
    for key in keys:
        bin_id = (key,day.weekday(),day.hour)
        item = heat.setdefault(bin_id,[0,0,0,0])
        for i,field in enumerate(("observed_ms","down_ms","failed","n")):
            item[i] += r[field]


def range_data(db, start, end):
    """Avoid holding a month of JSON or raw packets in the dashboard process."""
    heat, aggregate = {},{}
    short = end-start <= 30*MINUTE
    if short:
        raw = list(db.iter_samples(start,end))
        series,endpoints = raw_series(raw)
        grouped = defaultdict(list)
        for r in raw:
            grouped[(r["requested_ms"]//MINUTE)*MINUTE].append(r)
        it = (s for t,rows in grouped.items() for s in summarize(
            rows, max(t,start), min(t+MINUTE,end)))
    else:
        it = db.rollups(start,end)
    bucket = max(MINUTE,math.ceil((end-start)/(1500*MINUTE))*MINUTE)
    curves = {}
    for r in it:
        if r.get("outside") and r["kind"] in ("gateway","tcp","tcp6","device","internet","service","dns","https"):
            continue
        key = r["path"],r["kind"],r["target"]
        if key not in aggregate:
            aggregate[key] = empty_rollup(key,0)
        reduce_row(aggregate[key],r)
        heat_add(heat,r)
        if not short and r["kind"] in ("tcp","internet","gateway","dns","wifi","counters","https","device"):
            ix = r["minute_ms"]//bucket
            bk = (ix,key)
            if bk not in curves:
                curves[bk] = {**r,"minute_ms":max(start,ix*bucket),"last_minute":r["minute_ms"],
                              "breaks":[r["minute_ms"]] if r["failed"] or r["missing"] else []}
            else:
                c = curves[bk]
                if r["minute_ms"]-c.get("last_minute",c["minute_ms"])>MINUTE*1.5:
                    c["breaks"].append(c["last_minute"]+MINUTE)
                if r["failed"] or r["missing"]:
                    c["breaks"].append(r["minute_ms"])
                reduce_row(c,r)
                c["last_minute"]=r["minute_ms"]
                for f,fn in (("low",min),("high",max)):
                    if f in r:
                        c[f]=fn(c.get(f,r[f]),r[f])
    if not short:
        series,endpoints = envelope(curves.values(),bucket)
    length = max(0,end-start)
    byseries = list(aggregate.values())
    stats = {p:percentages(byseries,length,p) for p in (*PATHS,None)}
    return dict(series=series,endpoints=endpoints,totals=byseries,stats=stats,heat=heat,
                start_ms=start,end_ms=end)


def latest_by_target(rows, now):
    out = {}
    for r in rows:
        key = r["path"],r["kind"],r["target"]
        if r["finished_ms"] <= now and (key not in out or
                r["requested_ms"] >= out[key]["requested_ms"]):
            out[key] = r
    return list(out.values())


def current_paths(rows, now, history, recording):
    out = {}
    for path in PATHS:
        candidates = [s for s in rows if s["path"]==path and s["kind"]=="link"]
        if not candidates:
            out[path] = dict(path=path,up=False,verification="INITIALIZING",state="INITIALIZING",
                             history=[], **history["stats"][path])
            continue
        link = candidates[-1]
        d = link["details"]
        age = max(0,(now-link["finished_ms"])/1000)
        fresh = recording and age<=5 and link["finished_ms"]<=now
        def select(k, recent=8):
            return [r for r in rows if fresh and r["path"]==path and r["kind"]==k and
                    r["generation"]==link["generation"] and
                    r["details"].get("session")==d.get("session") and
                    0<=now-r["finished_ms"]<=recent*1000]
        gateway = select("gateway",3)
        internet = select("internet",5)
        dns = select("dns",10)
        web = select("https",23)
        qualified = [s for s in (select("tcp",6)+dns+web)
                     if s["verification"]=="VERIFIED" and s["details"].get("index")==d.get("index")
                     and s["details"].get("source") and s["details"].get("site") is True]
        qualified.sort(key=lambda s:s["finished_ms"])
        verification = link["verification"] if fresh else "UNVERIFIED"
        if verification in ("PARTIALLY_VERIFIED","UNVERIFIED") and qualified:
            verification = "VERIFIED"
        def latency(rs):
            return measured([r["latency_ms"] for r in rs if r["outcome"]=="SUCCESS"
                             and r["latency_ms"] is not None])
        view = dict(d)
        wire = select("wifi",10)
        if wire:
            view.update(wire[-1]["details"])
        view.update(history["stats"][path])
        view.update(path=path,state=d.get("site_state",link["verification"]),verification=verification,
                    generation=link["generation"], gateway_ms=latency(gateway),
                    internet_ms=latency([r for r in internet if r["verification"]=="VERIFIED"
                                         and r["details"].get("site") is True]),
                    internet_outcome=internet[-1]["outcome"] if internet else None,
                    dns_ms=latency(dns),dns_checks=len(dns),age_s=age,details=d,
                    https=(("Passed" if all(r["outcome"]=="SUCCESS" for r in web) else "Check results")
                           if web else "Not tested"),up=bool(d.get("up")) and fresh,
                    history=history["series"]["tcp"][path][-100:],
                    source=qualified[-1]["details"].get("source") if qualified else None,
                    independent_evidence=bool(qualified))
        if not view["history"]:
            view["history"]=history["series"]["gateway"][path][-100:]
        out[path] = view
    return out


def aligned_paths(paths, rows, now):
    """Require independent evidence for the same endpoint in the same fresh round."""
    checks = {}
    for r in rows:
        if r["kind"] != "tcp" or r["path"] not in PATHS or r["verification"] != "VERIFIED":
            continue
        p = paths[r["path"]]
        d = r["details"]
        if not (p.get("up") and p.get("site") and p.get("state") in ACTIVE_STATES and
                0 <= now - r["finished_ms"] <= 5500 and r["generation"] == p.get("generation")
                and d.get("site") is True and d.get("session")
                and d["session"] == p.get("session") and d.get("epoch_ms") is not None
                and d.get("guid") and d["guid"] == p.get("guid")
                and d.get("index") == p.get("index") and d.get("source") == p.get("address")):
            continue
        key = d["session"], d["epoch_ms"], r["target"]
        pair = checks.setdefault(key,{})
        pair[r["path"]] = d
        if len(pair)==2 and independent(*pair.values()):
            return True
    return False


def device_status(devices,latest,now,recording,paths=None):
    result = []
    for device in devices:
        checks = [r for r in latest if r["kind"]=="device" and r["target"]==device["id"]]
        def matches(r):
            if paths is None:
                return True
            p = paths.get(r["path"],{})
            return (p.get("up") and p.get("site") and p.get("generation")==r["generation"]
                    and p.get("session")==r["details"].get("session"))
        recent = [r for r in checks if recording and 0<=now-r["finished_ms"]<12_000 and matches(r)
                  and r["verification"] in ("VERIFIED","PARTIALLY_VERIFIED")]
        ok = [r for r in recent if r["outcome"]=="SUCCESS"]
        known = [r for r in recent if r["baseline"] and r["outcome"] not in UNKNOWN]
        state = ("USB · outside network" if device["connection"]=="USB" else
                 "Reachable" if ok else "No reply" if known else "Unverified")
        result.append({**device,"status":state,"checks":checks,
                       "latency_ms":measured([r["latency_ms"] for r in ok if r["latency_ms"] is not None])})
    return result


def diagnose(view):
    cfg = view["settings"]
    paths = view["paths"]
    now = view["now_ms"]
    live = [p for p in paths.values() if p.get("up")]
    gw = [p for p in live if p.get("gateway_ms") is not None]
    internet = [p for p in live if p.get("internet_ms") is not None]
    active = [i for i in view["incidents"] if i.get("end_ms") is None and
              i.get("status") not in ("RECOVERED","INSUFFICIENT EVIDENCE","HEALTHY")]
    outage = next((i for i in view["incidents"] if i.get("downtime") and
                   i.get("domain") in ("internet","wan","gateway") and
                   (i.get("confirmed_ms") or i.get("confirmed_failure_ms") or
                    i.get("status")=="CONFIRMED FAILURE")), None)
    def device_group(role):
        states = [d["status"] for d in view["devices"] if role in d["role"].lower()]
        if not states:
            return "Unconfirmed"
        if all(s=="Reachable" for s in states):
            return "Reachable"
        return "No reply" if "No reply" in states else "Unverified"
    pos, printers = device_group("pos"), device_group("printer")
    evidence = [f"{p['path']} gateway replied in {p['gateway_ms']:.1f} ms." for p in gw]
    evidence += [f"{p['path']} reached an external destination." for p in internet]
    missing = [p+" is not connected." for p in PATHS if not paths[p].get("up")]
    confidence = "UNKNOWN"
    action = "Review interface verification."
    diagnosis = "The current observations do not establish restaurant availability."
    headline, condition = "Waiting for evidence", "Observing"
    impact = "No confirmed operational impact."
    state = "Working" if internet else "Not tested"
    if not view["recording"]:
        condition,headline = "Paused", "Recording is not active"
        action = "Start recording or review Monitoring health."
    elif not live:
        condition,headline = "No active link","Waiting for a network adapter"
        action = "Check the laptop connection and power."
    elif all(p["state"]=="WRONG_NETWORK" for p in live):
        condition,headline = "Outside site","This is a different network"
        diagnosis = "The active gateway or Wi-Fi profile differs from the expected site. Only local checks are running."
        action = "Connect to the restaurant network, then confirm the gateway in Settings."
        confidence = "CONFIRMED"
    elif all(p["state"]=="INITIALIZING" for p in live):
        condition,headline = "Verifying site","Waiting for the gateway identity"
        diagnosis = "The saved gateway identity is not yet available in the local Windows cache."
        action = "Wait for a local reply. If the router was replaced, review the saved match in Settings."
    elif any(p["state"]=="VPN_INTERFERENCE" for p in live):
        condition,headline = "Check routes","A VPN may affect measurements"
        action = "Ask the network administrator to review the approved route."
    elif not cfg["site_confirmed"]:
        condition,headline = "Verify site", "Confirm the restaurant network"
        diagnosis = "The gateway matches the expected address. Site identity still needs confirmation."
        action = "Verify the location and gateway in Settings before enabling public checks."
    elif active:
        active.sort(key=lambda i:i.get("status")!="CONFIRMED FAILURE")
        item = active[0]
        headline = item.get("title","Investigating a change")
        condition = {"CONFIRMED FAILURE":"Incident","RECOVERING":"Recovering",
                     "OBSERVING":"Observing"}.get(item["status"],"Degraded")
        diagnosis = item.get("domain","Network observation").replace("_"," ").capitalize()
        evidence = (item.get("evidence") or []) + evidence
        missing += item.get("missing") or []
        action = item.get("action") or action
        confidence = item.get("confidence","UNKNOWN")
    elif internet:
        condition, headline = "Working","Internet access is working"
        confidence = "CONFIRMED"
        diagnosis = "At least one verified path reached an external service."
        action = "Keep recording. No disruption is indicated by these checks."
    elif not cfg["external"]:
        condition, headline = "Local only","Local gateway responding" if gw else "Checking the local network"
        diagnosis = "Public internet tests are off. Local reachability alone cannot establish internet service."
        action = "Review the site and authorize public checks in Settings."
    else:
        headline = "Waiting for verified external checks"
        action = "Review the probe evidence and route checks."
    if not internet and any(p.get("internet_outcome")=="NETWORK_UNREACHABLE" for p in live):
        state = "Checks failed"
    if not cfg["external"]:
        missing.append("Public checks are off.")
    if pos=="Unconfirmed":
        missing.append("POS identity has not been confirmed.")
    if pos=="No reply" or printers=="No reply":
        impact = "A configured device did not reply. Check its operation with staff."
    if view["staff"] and now-view["staff"][0]["ts_ms"]<5*MINUTE:
        impact = "Staff reported "+str(view["staff"][0]["data"].get("type","a problem")).lower()+"."
    return dict(**view["stats"][None], condition=condition,headline=headline,diagnosis=diagnosis,
                confidence=confidence,impact=impact,action=action,evidence=evidence,missing=missing,
                active=len(active),last_outage_ms=outage["start_ms"] if outage else None,
                internet_ms=measured([p["internet_ms"] for p in internet]), internet=state,
                pos=pos,printers=printers)
