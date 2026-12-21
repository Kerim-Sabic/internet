"""Deterministic network fixtures. These objects are never imported by the recorder."""
from dataclasses import replace
import time
from unittest.mock import Mock
from types import SimpleNamespace

import pytest

from app.model import Adapter, Result
from app.monitor import Recorder, check_binding, detect_gap, observation
from app.policy import (PUBLIC_TCP, counter_rates, independent, pick, plan, quorum,
                        resolver_set, site_state, valid_on_link)
from app.runtime import Lock, locked
from app.settings import device, validate
from app.storage import Database
from app.timeutil import utc_ms
from app.writer import Writer

LAN = Adapter("Ethernet",11,"eth-a","Ethernet","Surface",True,"192.168.100.10",24,
              "192.168.100.1",("192.168.100.1","8.8.8.8"),1000,"PARTIALLY_VERIFIED")
WLAN = replace(LAN,path="Wi-Fi",index=24,guid="wifi-b",address="192.168.100.12",
               details={"ssid":"Restaurant"})
CFG = validate({"external":True,"site_confirmed":True})


def jobs(t=0, adapters=(LAN, WLAN), cfg=CFG, **kw):
    return list(plan(t, pick(adapters,cfg),cfg,**kw))


def test_local_default_zero_external_and_no_synthetic_interfaces():
    for tick in range(60):
        for job in jobs(tick,(LAN,),validate({})):
            assert job.kind in {"gateway","route","health","event_poll","counters"}
            assert job.path != "Wi-Fi"
    assert {j.kind for j in jobs(adapters=())}=={"health","event_poll"}
    assert {j.path for j in jobs(adapters=(WLAN,))}=={"Wi-Fi","System"}


def test_dedup_stagger_and_alignment():
    js = jobs()
    assert [j.args for j in js if j.kind=="tcp" and j.path=="Ethernet"]==[(s,) for s in PUBLIC_TCP]
    assert len([j for j in js if j.kind=="system_dns"])==1
    assert resolver_set(LAN)=={"192.168.100.1":["gateway","dhcp"],
                               "8.8.8.8":["dhcp","google"],"1.1.1.1":["cloudflare"]}
    assert [(j.offset,j.target) for j in js if j.path=="Ethernet" and j.kind=="tcp"] == [
        (j.offset,j.target) for j in js if j.path=="Wi-Fi" and j.kind=="tcp"]
    assert not [j for j in jobs(1) if j.kind=="tcp"]
    assert len([j for j in jobs(1,enhanced=True) if j.kind=="tcp"])==6
    assert len([j for n in range(15) for j in jobs(n) if j.kind=="https"])==4


def test_wrong_network_disables_active_business_checks_and_public():
    other = replace(LAN,gateway="192.168.100.254")
    assert site_state(other,CFG)=="WRONG_NETWORK"
    assert site_state(replace(LAN,details={"vpn_active":True}),CFG)=="VPN_INTERFERENCE"
    assert site_state(WLAN,{**CFG,"expected_ssid":"Another"})=="WRONG_NETWORK"
    assert not [j for j in jobs(adapters=(other,)) if j.kind in ("dns","https","tcp","device")]
    assert site_state(replace(LAN,address="169.254.0.1"),CFG)=="SELF_ASSIGNED_ADDRESS"


def test_device_targets_no_usb_multicast_self_or_broadcast():
    devices = [device("A","Printer","USB",""), device("B","POS","Ethernet","192.168.100.125"),
               device("C","Printer","Wi-Fi","192.168.100.255")]
    checks = [j for j in jobs(cfg={**CFG,"devices":devices}) if j.kind=="device"]
    assert len(checks)==2 and {j.args[0] for j in checks}=={"192.168.100.125"}
    for ip in ("192.168.100.0","192.168.100.255","224.0.0.1",LAN.address,"10.0.0.2","1.1.1.1"):
        assert not valid_on_link(LAN,ip)


def result(target=PUBLIC_TCP[0], outcome="SUCCESS", gen=2):
    r = observation(100000,"tcp",target,dict(source=LAN.address,index=LAN.index,guid=LAN.guid),
                    outcome,LAN.path,"VERIFIED",gen)
    route=dict(ok=True,index=LAN.index,source=LAN.address,next_hop=LAN.gateway)
    r["details"].update(effective_source=LAN.address,route=route,route_after=route.copy(),
        binding=dict(ok=True,requested=LAN.index,observed=LAN.index),
        evidence=dict(route=True,route_after=True,source=True,binding=True))
    r["baseline"] = True
    r["latency_ms"] = 10.0
    return r


def test_same_default_route_and_stale_generation_rejected():
    r = result()
    check_binding(r,LAN,2)
    assert r["outcome"]=="SUCCESS"
    assert not independent(r["details"],r["details"])
    check_binding(r,WLAN,2)
    assert r["verification"]=="UNVERIFIED" and r["details"]["rejected_outcome"]=="SUCCESS"
    r = result()
    check_binding(r,LAN,3)
    assert r["outcome"]=="INTERFACE_UNAVAILABLE" and r["verification"]!="VERIFIED"


def test_quorum_no_unvalidated_outages():
    rows = [result(t,"TIMEOUT") for t in PUBLIC_TCP]
    assert quorum(rows)["outcome"]=="NETWORK_UNREACHABLE"
    assert quorum(rows[:1])["outcome"]=="TARGET_UNVERIFIED"
    rows[1]["baseline"]=rows[2]["baseline"]=False
    assert quorum(rows)["outcome"]=="TARGET_UNVERIFIED"
    assert quorum([rows[0], rows[0]])["outcome"]=="TARGET_UNVERIFIED"
    assert quorum([rows[0],result(PUBLIC_TCP[1])])["outcome"]=="SUCCESS"


def test_counter_rates_reset_rollover_and_dock():
    assert counter_rates({"rx_bytes":50},{"rx_bytes":1000050},1)["rx_mbps"]==8
    assert counter_rates({"rx_bytes":5000},{"rx_bytes":42},1)["delta_state"]=="reset"
    x = counter_rates({"rx_bytes":2**32-15},{"rx_bytes":10},1,bits=32)
    assert x["rx_bytes_delta"]==25 and x["delta_state"]=="rollover"
    assert counter_rates({"rx_bytes":0},{"rx_bytes":9000000000},1)["delta_state"]=="ok"
    assert counter_rates(None,{"rx_bytes":0},60)["delta_state"]=="baseline"


def test_monitor_faults_and_clock():
    assert detect_gap(0,1000,1000) is None
    assert detect_gap(0,61000,61000)["details"]["category"]=="scheduler_stall"
    assert detect_gap(60000,0,1000)["details"]["category"]=="clock_adjustment"


def test_duplicate_lock(tmp_path):
    path = tmp_path/"recorder.lock"
    with Lock(path) as ok:
        assert ok and locked(path)
    assert not locked(path)


def test_offline_end_to_end_recorder(tmp_path):
    db = Database(tmp_path/"offline.sqlite3").initialize()
    native = SimpleNamespace(discover=lambda:[LAN], icmp=lambda *a,**kw:Result("SUCCESS",3,"PARTIALLY_VERIFIED"),
        route=lambda *args:{"ok":True}, events=lambda t:[], counters=lambda a:{"rx_bytes":10})
    rec = Recorder(db,native,SimpleNamespace(),None)
    assert rec.loop(2)==0
    rows = db.samples(0,utc_ms()+1)
    assert sum(s["kind"]=="gateway" and s["outcome"]=="SUCCESS" for s in rows)==2
    assert db.get("heartbeat")["status"]=="stopped"
    assert not any(s["kind"]=="tcp" for s in rows)


def test_worker_queue_bounded(tmp_path):
    db = Database(tmp_path/"offline.sqlite3").initialize()
    w = Writer(db,None,CFG)
    for i in range(80):
        w.submit([result()],{})
    assert w.loss==16 and w.q.qsize()==64


def test_low_storage_reported_without_downtime(tmp_path,monkeypatch):
    db = Database(tmp_path/"offline.sqlite3").initialize()
    monkeypatch.setattr("app.writer.shutil.disk_usage",lambda path:SimpleNamespace(free=500))
    w = Writer(db,None,CFG)
    w.submit([result()],{})
    w.finish.set()
    w.work()
    assert w.low and not db.samples(0,200000)
    assert db.get("heartbeat")["lost"]==1
