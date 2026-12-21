"""Contract tests across the scheduler, bind gate, SQLite, replay and dashboard.

All adapter identities and answers are in-memory fixtures. No native driver is used.
"""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.collector import run
from app.history import aligned_paths, current_paths, device_status, diagnose
from app.investigation import Replay, narrative, waterfall
from app.model import Result
from app.monitor import Recorder, observation, check_binding, MAX_PENDING
from app.policy import Job, plan, quorum, independent, PUBLIC_TCP, pick
from app.settings import device, validate
from app.storage import Database, summarize
from app.timeutil import utc_ms
from app.view import ViewBuilder
from tests.test_monitor import LAN, WLAN, CFG

T = 1_760_000_000_000


def sample(t, a, kind, outcome="SUCCESS", site=True, *, session="s", gen=2, target="1.1.1.1"):
    details = {**a.to_dict(), "source": a.address, "index": a.index, "site": site,
               "epoch_ms": t, "session": session, "site_state": "PARTIALLY_VERIFIED"}
    if kind == "link":
        target = a.path
    state = "PARTIALLY_VERIFIED" if kind in ("link","gateway","device") else "VERIFIED"
    r = observation(t,kind,target,details,outcome,a.path,state,gen,
                    1000 if kind in ("link","gateway") else 2000)
    r.update(baseline=True,latency_ms=12.3 if outcome=="SUCCESS" else None)
    return r


def database(path, rows=()):
    db = Database(path/"isolated.db").initialize()
    db.settings(CFG)
    with db.transaction() as c:
        db.write(c, rows)
    db.set("heartbeat",dict(status="recording",session="s",time_ms=T,started_ms=T-6000,
                            discovery_ok=True))
    return db


def test_no_public_jobs_with_independent_flags_including_nominal_gateway():
    for external, site in ((True,False), (False,False), (False,True)):
        cfg=validate(dict(external=external,site_confirmed=site,ipv6=True))
        for tick in range(60):
            js=list(plan(tick, pick([LAN,WLAN],cfg),cfg))
            assert not {"dns","tcp","tcp6","https","system_dns"} & {j.kind for j in js}


def test_verified_round_to_dashboard_and_replay(tmp_path):
    rows=[]
    for a in (LAN,WLAN):
        rows.append(sample(T-500,a,"link"))
        raw=[sample(T-500,a,"tcp",target=d) for d in PUBLIC_TCP]
        verdict=quorum(raw)
        assert verdict["details"]["session"]=="s"
        assert verdict["details"]["site"] is True
        rows.extend(raw+[verdict])
    db=database(tmp_path,rows)
    v=ViewBuilder(db).fetch(now=T)
    assert v["summary"]["condition"]=="Working" and v["dual"]
    assert v["paths"]["Wi-Fi"]["internet_ms"]==12.3
    assert v["paths"]["Ethernet"]["internet_outcome"]=="SUCCESS"
    item = dict(id="staff1", ts_ms=T, data={"type":"POS froze"})
    replay=Replay(db,item)
    for p in replay.frame(T-600,CFG)["paths"].values():
        assert not p.get("up") and not p.get("history")
    assert replay.frame(T,CFG)["paths"]["Ethernet"]["internet_ms"]==12.3
    assert replay.frame(T+15_000,CFG)["paths"]["Ethernet"]["internet_ms"] is None


@pytest.mark.parametrize("change",("source","guid","index","session","epoch","target","offsite",
                                   "unverified","changed_generation","too_old","disconnected"))
def test_mixed_batches_never_dual(tmp_path,change):
    rows=[sample(T,a,k) for a in (LAN,WLAN) for k in ("link","tcp")]
    r=rows[-1]
    if change in ("source","guid","index","session"):
        r["details"][change]=dict(source=LAN.address,guid=LAN.guid,index=LAN.index,session="old")[change]
    if change=="epoch":
        r["details"]["epoch_ms"]-=2000
    if change=="target":
        r["target"]="8.8.8.8"
    if change=="offsite":
        r["details"]["site"]=False
    if change=="unverified":
        r["verification"]="UNVERIFIED"
    if change=="changed_generation":
        r["generation"]+=1
    if change=="too_old":
        r["finished_ms"]-=7000
    if change=="disconnected":
        rows[-2]["details"]["up"]=False
    assert not ViewBuilder(database(tmp_path,rows)).fetch(now=T)["dual"]


def test_session_and_identity_changes_are_not_crossed():
    rows=[sample(T,LAN,"tcp","TIMEOUT",target=t) for t in PUBLIC_TCP[:2]]
    rows[1]["details"]["session"]="changed"
    assert quorum(rows)["outcome"]=="TARGET_UNVERIFIED"
    rows[1]["details"]["session"]="s"
    rows[0]["details"].pop("source")
    assert quorum(rows)["outcome"]=="TARGET_UNVERIFIED"
    old=replace(LAN,details={"ipv6":["2001:db8::1"],"gateway6":"fe80::1"})
    new=replace(old,details={"ipv6":["2001:db8::2"],"gateway6":"fe80::1"})
    assert old.identity!=new.identity
    assert not independent(dict(index=2,source="a",guid="one"),dict(index=3,source="b",guid="ONE"))


def test_missing_device_coverage_after_config_change(tmp_path):
    device1=device("POS","POS","Ethernet","192.168.100.8")
    rows=[sample(T,LAN,"link",gen=3),sample(T-1000,LAN,"device",target=device1["id"])]
    db=database(tmp_path,rows)
    db.settings({"devices":[device1]})
    v=ViewBuilder(db).fetch(now=T)
    assert v["devices"][0]["status"]=="Unverified"


def test_monitor_incident_never_marks_last_outage(tmp_path):
    db=database(tmp_path,[sample(T-500,LAN,"link")])
    item=dict(id="test",title="System time changed",status="RECOVERED",domain="monitoring",
              confirmed_ms=T-3000,start_ms=T-4000,end_ms=T-2000,downtime=False)
    db.add_record("incident",T-4000,item)
    assert ViewBuilder(db).fetch(now=T)["summary"]["last_outage_ms"] is None
    assert "downtime is unknown" in narrative(item)
    assert "reply returned" not in narrative(item)
    db.add_record("incident",T-9000,{**item,"domain":"internet","downtime":True,"start_ms":T-9000})
    assert ViewBuilder(db).fetch(now=T)["summary"]["last_outage_ms"]==T-9000


@pytest.mark.parametrize("kind",["dns","tcp","tcp6","https","internet","service"])
def test_unverifiable_and_offsite_time_is_unknown(kind):
    rows=[sample(T,LAN,kind,site=False),sample(T+2000,LAN,kind,"TIMEOUT")]
    rows[1]["verification"]="UNVERIFIED"
    r=summarize(rows,T,T+4000)[0]
    assert r["observed_ms"]==0 and r["missing"]==2 and r["down_ms"]==0


def test_concurrent_collector_does_not_overwrite_an_unexpected_guid(tmp_path):
    from time import perf_counter
    j=Job("tcp","1.1.1.1",LAN,args=("1.1.1.1",))
    probes=SimpleNamespace(tcp=lambda *a,**k: Result("SUCCESS",2,"VERIFIED",
                          dict(index=LAN.index,source=LAN.address,guid="another")))
    r=run(j,2,T,perf_counter(),None,probes,tmp_path,T)
    assert r["details"]["requested_guid"]==LAN.guid
    check_binding(r,LAN,2)
    assert r["outcome"]=="TARGET_UNVERIFIED"


def test_machine_saturation_is_measurement_gap(tmp_path):
    native=Mock()
    probes=Mock()
    r=run(Job("tcp","1.1.1.1",LAN),2,T,0,native,probes,tmp_path,0)
    assert r["outcome"]=="MONITORING_GAP" and not probes.mock_calls
    rec=Recorder(database(tmp_path),native,probes,None)
    try:
        rec.pending={n:() for n in range(MAX_PENDING)}
        rec.schedule(Job("tcp","1.1.1.1",LAN),T,0)
        assert rec.rows[0]["outcome"]=="MONITORING_GAP"
        assert len(rec.pending)==MAX_PENDING
    finally:
        rec.control.close()
        rec.pool.shutdown()


def test_never_passing_qtype_is_not_proven_dns_downtime(tmp_path):
    rec=Recorder(database(tmp_path),None,None,None)
    rec.generations[LAN.path]=2
    try:
        for qt,outcome in (("A","SUCCESS"),("AAAA","DNS_FAILURE"),("A","DNS_FAILURE")):
            j=Job("dns","1.1.1.1",LAN,extra={"qtype":qt})
            from tests.test_monitor import result
            row=sample(T,LAN,"dns",outcome)
            row["details"].update(result()["details"])
            rec.complete(row,j,T)
            assert row["baseline"] is (qt=="A")
    finally:
        rec.control.close()
        rec.pool.shutdown()


def test_waterfall_gaps_and_recovery_order():
    rows=[sample(T,LAN,"gateway"), sample(T+1000,LAN,"gateway","TIMEOUT"),
          sample(T+2000,LAN,"gateway","MONITORING_GAP"),
          sample(T+3000,LAN,"gateway","LATE_RESPONSE")]
    data=waterfall(rows)[0]
    assert data["healthy"]==T and data["failure"]==T+1000 and data["recovery"]==T+3000
    assert data["missing"]==1 and data["failed"]==1
