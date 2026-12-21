"""Proof continuity from socket creation to the collector and service verdict."""
from __future__ import annotations

from dataclasses import replace
from itertools import permutations
import time

import pytest

from app import probes
from app.collector import run
from app.history import raw_series, percentages
from app.monitor import Recorder, check_binding
from app.policy import Job, PUBLIC_TCP, plan, quorum, site_state
from app.storage import summarize
from tests.test_monitor import LAN, WLAN, CFG, result
from tests.test_integration import database, sample, T
from tests.test_probes_fakes import install, ETH, WIFI, PUBLIC4, PUBLIC6
from tests.test_probes_dns import serve, ok_reply
from tests.test_probes_https import pki, tls, URL


def accepted(job):
    r = run(job,2,T,time.perf_counter(),None,probes,None,T)
    check_binding(r,job.adapter,2)
    assert r["verification"]=="VERIFIED" and r["outcome"]=="SUCCESS", r["details"]


@pytest.mark.parametrize("adapter,dest",[(ETH,PUBLIC4),(WIFI,PUBLIC6)])
def test_tcp_proof_matches_recorder(monkeypatch,adapter,dest):
    install(monkeypatch)
    accepted(Job("tcp6" if ":" in dest else "tcp",dest,adapter,2,args=(dest,)))


def test_dns_proof_matches_recorder(monkeypatch):
    net=install(monkeypatch)
    serve(net, lambda q:ok_reply(q,"1.1.1.1"))
    accepted(Job("dns",ETH.gateway,ETH,5,args=(ETH.gateway,"example.org","A")))


def test_https_combined_route_proof_accepted(tls):
    tls()
    accepted(Job("https","Example",ETH,15,args=(ETH.gateway,URL,204)))


@pytest.mark.parametrize("defect",["route","route_after","index","binding","effective_source",
                                   "rejected","wrong_next_hop","no_route"])
def test_integrity_gate_requires_complete_socket_proof(defect):
    r=result()
    d=r["details"]
    if defect in ("route","route_after"):
        d[defect]["ok"]=False
    if defect=="index":
        d["route"]["index"]=WLAN.index
    if defect=="binding":
        d["binding"]["observed"]=WLAN.index
    if defect=="effective_source":
        d["effective_source"]=WLAN.address
    if defect=="rejected":
        d["evidence"]["route_after"]=False
    if defect=="wrong_next_hop":
        d["route_after"]["next_hop"]="192.0.2.1"
    if defect=="no_route":
        d.pop("route")
    check_binding(r,LAN,2)
    assert r["outcome"]=="TARGET_UNVERIFIED" and r["verification"]=="UNVERIFIED"


def test_connection_refused_is_not_an_internet_outage():
    rows = [result(t,"CONNECTION_REFUSED") for t in PUBLIC_TCP]
    assert quorum(rows)["outcome"]=="TARGET_UNVERIFIED"
    rows[1]["outcome"]=rows[2]["outcome"]="TIMEOUT"
    assert all(quorum(r)["outcome"]=="TARGET_UNVERIFIED" for r in permutations(rows))
    rows[2]["outcome"]="SUCCESS"
    assert all(quorum(r)["outcome"]=="SUCCESS" for r in permutations(rows))
    rows[2]["generation"]+=1
    assert all(quorum(r)["outcome"]=="TARGET_UNVERIFIED" for r in permutations(rows))


def test_site_identity_rule_and_system_dns_containment():
    c={**CFG,"ethernet_network":"a"*64}
    matching=replace(LAN,details={"gateway_identity":"a"*64})
    foreign=replace(LAN,details={"gateway_identity":"b"*64})
    assert site_state(LAN,c)=="INITIALIZING"
    assert site_state(matching,c)=="PARTIALLY_VERIFIED"
    assert site_state(foreign,c)=="WRONG_NETWORK"
    no_default=replace(LAN,details={"virtual_default_route":True})
    assert not any(j.kind=="system_dns" for j in plan(0,{"Ethernet":no_default},CFG))
    plans=list(plan(0,{"Wi-Fi":WLAN,"Ethernet":foreign},c))
    assert not any(j.kind=="system_dns" for j in plans)
    assert {j.path for j in plans if j.kind=="tcp"}=={"Wi-Fi"}


def test_local_measurement_outside_site_is_preserved_but_not_scored():
    rows=[sample(T,LAN,"gateway",site=False),sample(T+1000,LAN,"gateway","TIMEOUT",site=False)]
    for r in rows:
        r["verification"]=r["details"]["site_state"]="WRONG_NETWORK"
    metrics=summarize(rows,T,T+2000)
    series,_=raw_series(rows)
    assert all(v is None for _,v in series["loss"]["Ethernet"])
    assert metrics[0]["loss_n"]==0 and metrics[0]["observed_ms"]==0 and metrics[0]["n"]==2
    assert percentages(metrics,2000,None)["loss"] is None


@pytest.mark.parametrize("pair,expected",[((LAN,),False),((LAN,WLAN),True)])
def test_service_has_explicit_scope_for_one_vs_two_adapters(tmp_path,pair,expected):
    rec=Recorder(database(tmp_path),None,None,None)
    try:
        rec.generations={"Ethernet":2,"Wi-Fi":2}
        rec.expected[T]={a.path for a in pair}
        for a in pair:
            rec.epochs[T,a.path]=[sample(T,a,"tcp","TIMEOUT",target=t) for t in PUBLIC_TCP]
        rec.collect()
        service=next(r for r in rec.rows if r["kind"]=="service")
        assert service["details"]["dual"] is expected
        assert service["details"]["distinct"] is expected
        assert service["details"]["scope"]==("dual" if expected else "single")
        assert service["details"]["paths"]==[a.path for a in pair]
    finally:
        rec.control.close()
        rec.pool.shutdown()
