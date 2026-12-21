"""Intervention comparisons use adjacent equivalent Sarajevo trading periods."""
from __future__ import annotations

import datetime as dt

from app.history import combine, percentages, ratio
from app.storage import merge_rollups
from app.timeutil import DAY, MINUTE, local, stamp


def week_before(timestamp):
    return int((local(timestamp)-dt.timedelta(days=7)).timestamp()*1000)


def period(db, start, end):
    rows = merge_rollups(r for r in db.rollups(start,end) if not r.get("outside"))
    metrics = percentages(rows,end-start,None)
    gw = combine(rows,"gateway")
    dns = combine(rows,"dns")
    service = combine(rows,"service")
    incidents = [r for r in db.records("incident",start,end,limit=20000)
                 if r["data"].get("status") not in ("INSUFFICIENT EVIDENCE","OBSERVING")]
    pos = [r for r in db.records("staff",start,end,limit=20000)
           if r["data"].get("type") in ("POS froze","Order failed","Payment issue")]
    return {**metrics,"start":start,"end":end,"n":service["n"] or combine(rows,"internet")["n"],
            "gateway_ms":gw["latency_sum"]/gw["latency_count"] if gw["latency_count"] else None,
            "dns":ratio(dns["ok"],dns["ok"]+dns["failed"]),
            "incidents":len(incidents), "pos":len(pos)}


def compare(db, at, now):
    after_end = min(now, int((local(at)+dt.timedelta(days=7)).timestamp()*1000))
    if after_end<=at:
        raise ValueError("No time has elapsed since the intervention.")
    a,b = (week_before(at),week_before(after_end))
    before = period(db,a,b)
    after = period(db,at,after_end)
    warnings = []
    if (b-a)!=(after_end-at):
        warnings.append("The local clock changed during one period.")
    if after_end-at<60*MINUTE:
        warnings.append("Less than one hour has elapsed.")
    if any(not x.get("coverage") or x["coverage"]<90 or x["n"]<100 or x["availability"] is None
           for x in (before,after)):
        warnings.append("Require at least 90% direct-check coverage and 100 observations in each period.")
    if any(x["ts_ms"]!=at for window in ((a,b),(at,after_end)) for x in db.records("change",*window)):
        warnings.append("Additional maintenance occurred in a comparison window.")
    if warnings:
        verdict = "INSUFFICIENT DATA"
    else:
        delta = after["availability"]-before["availability"]
        verdict = "IMPROVED" if delta>=0.1 else "WORSENED" if delta<=-0.1 else "NO MATERIAL CHANGE"
    return dict(before=before,after=after,verdict=verdict,warnings=warnings,
                caveat="Matched to the same Sarajevo hours a week earlier. A change of 0.1 percentage "
                       "point in observed availability is the display threshold. Staffing, load, "
                       "provider work and seasonal effects may differ. This comparison cannot prove causation.")
