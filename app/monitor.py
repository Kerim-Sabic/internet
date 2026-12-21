"""Monotonic recorder and per-interface evidence gate. Contains no presentation code."""
from __future__ import annotations

import concurrent.futures as futures
import contextlib
import ipaddress
import json
import math
import os
import sqlite3
import time
import uuid

from . import runtime
from .collector import run
from .model import Adapter, PATHS, Sample, UNKNOWN
from .policy import (ACTIVE_STATES, Job, counter_rates, pick, plan, quorum, site_state, independent,
                     PUBLIC_TCP)
from .runtime import LOG
from .storage import Database, get_meta, set_meta, store_record
from .timeutil import utc_ms, MINUTE
from .writer import Writer

MAX_WORKERS = 20
GATEWAY_WORKERS = 2
LOCAL_WORKERS = 2
MAX_PENDING = 32


def observation(t, kind, target, details, outcome="SUCCESS", path="System",
                state="UNVERIFIED", gen=0, interval=1000):
    return Sample(t,t,t,0,0,path,kind,target,outcome,state,None,details,interval,gen,
                  outcome == "SUCCESS").to_dict()


def gap(t, reason, **details):
    return observation(t,"gap","monitor",{"category":reason, **details},"MONITORING_GAP")


def detect_gap(prev, wall, delta_mono):
    if prev is None:
        return None
    elapsed = wall-prev
    drift = elapsed-delta_mono
    if abs(drift)>1500:
        return gap(wall,"clock_adjustment",wall_delta_ms=elapsed,monotonic_delta_ms=delta_mono)
    if delta_mono > 2500:
        return gap(wall,"scheduler_stall",wall_delta_ms=elapsed,monotonic_delta_ms=delta_mono)
    return None


def complete_proof(details, adapter):
    """Independently recheck the immutable proof supplied by app.probes."""
    flags = details.get("evidence") or {}
    if not all(flags.get(k) is True for k in ("route","route_after","source","binding")):
        return False
    binding = details.get("binding") or {}
    if not (binding.get("ok") is True and
            binding.get("observed") == binding.get("requested") == adapter.index):
        return False
    def ip(v):
        return ipaddress.ip_address(str(v).split("%")[0])
    try:
        # Discovery may supply CIDR notation or a scope suffix for an IPv6
        # interface. Socket and route evidence must contain bare addresses.
        allowed = {ip(str(a).split("/")[0]) for a in
                   [adapter.address,*(adapter.details.get("ipv6") or [])] if a}
        if ip(details.get("effective_source")) not in allowed or ip(details.get("source")) not in allowed:
            return False
        first = details.get("route")
        routes = details.get("routes") or [first]
        after = details.get("route_after")
        after = after if isinstance(after,list) else [after]
        if not first or routes[0]!=first or len(routes)!=len(after):
            return False
        for pre,post in zip(routes,after):
            if not all(isinstance(r,dict) and r.get("ok") is True and
                       r.get("index")==adapter.index and ip(r.get("source")) in allowed
                       for r in (pre,post)):
                return False
            if (ip(pre["source"]) != ip(post["source"]) or
                    pre.get("next_hop") != post.get("next_hop")):
                return False
        return (ip(details["source"])==ip(first["source"]) and
                ip(details["effective_source"])==ip(after[-1]["source"]))
    except (KeyError,IndexError,TypeError,ValueError):
        return False


def check_binding(row, adapter, generation):
    """Fail closed even for a stale successful worker result."""
    if row["path"] not in PATHS:
        return
    if row["generation"] != generation:
        row["details"]["rejected_outcome"] = row["outcome"]
        row.update(outcome="INTERFACE_UNAVAILABLE", verification="UNVERIFIED")
        row["details"]["reason"] = "Adapter changed while the request was running."
        return
    if row["kind"] in ("gateway","device"):
        if row["verification"] == "VERIFIED":
            row["verification"] = "PARTIALLY_VERIFIED"
        return
    if row["kind"] not in ("tcp","tcp6","dns","https"):
        return
    d = row["details"]
    good = (adapter.up and adapter.index and d.get("index") == adapter.index and
            adapter.guid and d.get("guid") == adapter.guid
            and complete_proof(d,adapter))
    if not good or row["verification"] != "VERIFIED":
        if row["verification"] == "VERIFIED":
            row["verification"] = "UNVERIFIED"
            d["reason"] = "Current source, binding or route evidence was missing or inconsistent."
        if row["outcome"] in ("SUCCESS","TIMEOUT","NETWORK_UNREACHABLE","HOST_UNREACHABLE",
                              "CONNECTION_REFUSED","LATE_RESPONSE"):
            d["rejected_outcome"] = row["outcome"]
            row["outcome"] = "TARGET_UNVERIFIED"


class Recorder:
    def __init__(self, db, native, probes, engine):
        self.db, self.native, self.probes = db, native, probes
        self.cfg = db.settings()
        self.writer = Writer(db, engine, self.cfg)
        self.adapters = {}
        self.generations = {k:0 for k in PATHS}
        self.baselines = set()
        self.counters = {}
        self.wireless = {}
        self.pending = {}
        self.epochs = {}
        self.expected = {}
        self.rows = []
        self.since_ms = utc_ms()-MINUTE
        self.components = {}
        self.capture_until = 0
        self.snapshot_due = True
        self.last_capture = -100
        self.sleep_lock = False
        self.session = uuid.uuid4().hex
        self.pool = futures.ThreadPoolExecutor(max_workers=MAX_WORKERS,thread_name_prefix="vera-probe")
        self.echo_pool = futures.ThreadPoolExecutor(max_workers=GATEWAY_WORKERS,thread_name_prefix="vera-router")
        self.local_pool = futures.ThreadPoolExecutor(max_workers=LOCAL_WORKERS,thread_name_prefix="vera-host")
        self.extra_deferred = 0
        self.known_hardware = set()
        self.discovery_ok = False
        self.control = self.db.connect(True)

    def event(self, now, category, path="System", **data):
        self.rows.append(observation(now,"event",category,{"category":category,**data},path=path))

    def component(self, key, now, error=""):
        item = self.components.setdefault(key, {"last_ok":None, "last_error":"", "runs":0, "errors":0})
        item["runs"] += 1
        if error:
            item.update(last_error=error, last_error_ms=now, errors=item["errors"]+1)
        else:
            item["last_ok"] = now

    def discover(self, now, requested=None, delay_ms=0.0):
        began = time.perf_counter()
        try:
            seen = self.native.discover()
            selected = pick(seen, self.cfg)
            self.component("interfaces", now)
            self.discovery_ok = True
        except Exception as exc:
            self.component("interfaces", now, type(exc).__name__)
            self.rows.append(gap(now,"interface_discovery_error",error=type(exc).__name__))
            self.discovery_ok = False
            for path in PATHS:
                self.generations[path] += 1
            self.baselines.clear()
            return {}
        elapsed = round(1000*(time.perf_counter()-began),3)
        for path, a in selected.items():
            old = self.adapters.get(path)
            state = site_state(a,self.cfg)
            changed = old is None or old.identity != a.identity or old.state != a.state
            if old and (old.details.get("vpn_active") != a.details.get("vpn_active") or
                        old.details.get("profile") != a.details.get("profile")):
                changed = True
            if changed:
                self.generations[path] += 1
                self.baselines = {k for k in self.baselines if k[0] != path}
                self.counters.pop(path,None)
                self.wireless.pop(path,None)
                if old:
                    category = "interface_change"
                    if old.up and not a.up:
                        category = "dock_removed" if path=="Ethernet" and a.details.get("absent") else "link_down"
                    elif not old.up and a.up:
                        category = "link_up"
                    elif old.gateway != a.gateway:
                        category = "gateway_change"
                    elif old.address != a.address:
                        category = "dhcp_change"
                    elif a.details.get("vpn_active"):
                        category = "vpn_interference"
                    self.event(now,category,path,before=old.to_dict(),after=a.to_dict())
                    self.snapshot_due = True
            if old and old.speed_mbps and a.speed_mbps and old.speed_mbps>=1000 and a.speed_mbps<=100:
                self.event(now,"speed_reduction",path,before=old.speed_mbps,after=a.speed_mbps)
            if path=="Wi-Fi" and old and old.up and not a.up and selected["Ethernet"].up:
                self.event(now,"wifi_disconnected_while_wired",path)
            meta = a.to_dict()
            meta.update(a.details)
            meta.pop("details",None)
            meta.update(site=state in ACTIVE_STATES and self.cfg["site_confirmed"],
                        site_state=state, session=self.session, discovered_state=a.state)
            outcome = "SUCCESS" if a.up else "INTERFACE_UNAVAILABLE"
            if state == "SELF_ASSIGNED_ADDRESS":
                outcome = state
            row = observation(now if requested is None else requested,"link",path,meta,
                              outcome,path,state,self.generations[path])
            row.update(started_ms=now,finished_ms=utc_ms(),elapsed_ms=elapsed,delay_ms=delay_ms)
            self.rows.append(row)
        self.adapters = selected
        return selected

    def schedule(self, job, epoch, clock):
        due = clock+job.offset
        requested = epoch + round(job.offset*1000)
        gen = self.generations.get(job.path,0)
        if job.kind == "tcp":
            self.expected.setdefault(epoch,set()).add(job.path)
        if (len(self.pending) >= MAX_PENDING or
                any(old.key == job.key for old,*_ in self.pending.values())):
            self.rows.append(observation(requested, job.kind,job.target,
                             {"reason":"worker still busy", "epoch_ms":epoch},
                             "MONITORING_GAP",job.path,gen=gen,interval=job.period*1000))
            self.component(job.kind,utc_ms(),"Worker busy")
            return
        # Slow DNS and application sockets must not starve local host checks or
        # the two once-per-second gateway probes.
        pool = self.echo_pool if job.kind=="gateway" else self.local_pool if job.kind in (
            "health","event_poll","counters","wifi","route") else self.pool
        work = pool.submit(run,job,gen,requested,due,self.native,self.probes,
                                self.db.path.parent,self.since_ms)
        self.pending[work] = (job,gen,due,epoch)

    def complete(self, row, job, epoch):
        now = utc_ms()
        d = row["details"]
        d.update(epoch_ms=epoch,session=self.session)
        if job.adapter:
            a = self.adapters.get(job.path) or job.adapter
            check_binding(row,a,self.generations[job.path])
            state = site_state(a,self.cfg)
            d.update(site=state in ACTIVE_STATES and self.cfg["site_confirmed"],site_state=state)
            if state not in ACTIVE_STATES and job.kind in ("gateway","route"):
                row["verification"] = state
        outcome = row["outcome"]
        # A successful A query is not a healthy baseline for an AAAA query.
        key = job.key + ((job.extra["qtype"],) if job.kind == "dns" else ())
        if outcome == "SUCCESS":
            self.baselines.add(key)
        row["baseline"] = key in self.baselines
        self.component(job.kind,now,outcome if outcome in UNKNOWN else "")
        if job.kind == "event_poll" and outcome == "SUCCESS":
            events = d.pop("events", [])
            for event in events:
                if event.get("category")=="source_error":
                    d.setdefault("source_errors",[]).append(event.get("data",{}).get("error","Unavailable"))
                    self.component("event_poll",now,d["source_errors"][-1])
                stamp = int(event.get("timestamp_ms",now))
                if self.since_ms < stamp <= now:
                    self.rows.append(observation(stamp,"event",event.get("category","Windows"),
                                                event))
            self.since_ms = max(self.since_ms, row["started_ms"])
            d.update(count=len(events))
        elif job.kind == "counters" and outcome == "SUCCESS":
            prev,prev_mono = self.counters.get(job.path,(None,0))
            for key in ("rx_mbps","tx_mbps"):
                if key in d:
                    d["negotiated_"+key]=d.pop(key)
            mono = d.get("mono_ms",time.perf_counter()*1000)/1000
            d.update(counter_rates(prev,d,mono-prev_mono))
            self.counters[job.path] = (d.copy(),mono)
        elif job.kind == "wifi" and outcome == "SUCCESS":
            old = self.wireless.get(job.path,{})
            if old.get("bssid") and d.get("bssid") and old["bssid"] != d["bssid"]:
                self.event(now,"roam",job.path,before=old["bssid"],after=d["bssid"])
            self.wireless[job.path] = d.copy()
        elif job.kind == "tcp":
            self.epochs.setdefault((epoch,job.path),[]).append(row)
        if (job.kind in ("gateway","tcp","dns","device","https") and row["baseline"] and
                outcome != "SUCCESS" and outcome not in UNKNOWN and d.get("site_state") in ACTIVE_STATES):
            mono = time.perf_counter()
            if mono - self.last_capture > 60:
                self.last_capture = mono
                self.snapshot_due = True
                self.capture_until = mono+20
                self.event(now,"enhanced_sampling",job.path,trigger=job.kind,seconds=20)
        self.rows.append(row)

    def collect(self):
        for f, (job,gen,due,epoch) in list(self.pending.items()):
            if not f.done():
                if time.perf_counter()-due > 25:
                    raise TimeoutError("Probe worker failed to return within its hard limit")
                continue
            del self.pending[f]
            try:
                row = f.result()
                self.complete(row,job,epoch)
            except Exception as exc:
                LOG.exception("Worker result rejected")
                self.rows.append(gap(utc_ms(),"worker_error",error=type(exc).__name__,kind=job.kind))
        for t, paths in list(self.expected.items()):
            if not (all(len(self.epochs.get((t,p),[])) >= len(PUBLIC_TCP) for p in paths)
                    or abs(utc_ms()-t)>2300):
                continue
            verdicts = []
            for p in sorted(paths):
                group = self.epochs.pop((t,p),[])
                if group and all(r["generation"]==self.generations[p] for r in group):
                    verdicts.append(quorum(group))
            del self.expected[t]
            if not verdicts:
                continue
            self.rows.extend(verdicts)
            passing = [r for r in verdicts if r["outcome"]=="SUCCESS"]
            distinct = (len(verdicts)==2 and all(r["verification"]=="VERIFIED" for r in verdicts)
                        and independent(verdicts[0]["details"], verdicts[1]["details"]))
            failure = ((len(paths)==1 or distinct) and len(paths)==len(verdicts) and
                       all(r["outcome"]=="NETWORK_UNREACHABLE" for r in verdicts))
            status = "SUCCESS" if passing else "NETWORK_UNREACHABLE" if failure else "TARGET_UNVERIFIED"
            exemplar = (passing or verdicts)[0]
            self.rows.append({**exemplar,"path":"System","kind":"service","target":"internet",
                              "outcome":status,"baseline":bool(passing or failure),
                              "verification":"VERIFIED" if passing or failure else "UNVERIFIED",
                              "details":{"derived":True,"paths":sorted(paths),"distinct":distinct,
                                         "dual":distinct, "scope":"dual" if distinct else
                                         "single" if len(paths)==1 else "partial",
                                         "site":True,"epoch_ms":t,"session":self.session}})
        for key in list(self.epochs):
            if key[0] not in self.expected:
                del self.epochs[key]

    def persist(self, now):
        if not self.rows:
            return
        info = {"components":{k:v.copy() for k,v in self.components.items()},
                "pending":len(self.pending), "session":self.session,
                "enhanced":time.perf_counter()<self.capture_until,
                "deferred_rounds":self.extra_deferred,
                "sleep_prevention":self.sleep_lock, "discovery_ok":self.discovery_ok}
        self.writer.submit(self.rows,info)
        self.rows = []

    def equipment(self, now):
        # Ingest operator observations at their actual timestamps, once only.
        # Historical readings remain in records for replay and are not new incidents.
        for kind in ("switch","router"):
            for item in self.db.records(kind, now-60000, now+1,limit=8):
                if item["id"] in self.known_hardware:
                    continue
                self.known_hardware.add(item["id"])
                ts = item["ts_ms"]
                data = item["data"]
                readings = data.get("ports",[]) if kind == "switch" else [data]
                for reading in readings:
                    self.rows.append(observation(ts, kind, str(reading.get("port","Huawei")),
                                     {**reading,"source_record":item["id"]}))
        if len(self.known_hardware)>512:
            self.known_hardware = {r["id"] for k in ("switch","router")
                                   for r in self.db.records(k,now-60000,now+1)}

    def startup(self):
        now = utc_ms()
        with self.db.transaction() as conn:
            last = get_meta(conn,"heartbeat",{})
            if last:
                self.rows.append(gap(now,"restart" if last.get("status")!="stopped" else "recording_resumed",
                                     previous_ms=last.get("time_ms")))
            for r in conn.execute("SELECT id,ts_ms,data FROM records WHERE kind='incident' AND "
                                  "json_extract(data,'$.end_ms') IS NULL"):
                data = json.loads(r[2])
                data["status"] = "INSUFFICIENT EVIDENCE"
                data["end_ms"] = max(r[1],last.get("time_ms",now))
                data["interrupted"] = True
                data.setdefault("missing",[]).append("Recording ended before recovery was confirmed.")
                store_record(conn,"incident",r[1],data,r[0])
        self.event(now,"recorder_started",session=self.session)
        self.writer.start()

    def loop(self, seconds=None):
        self.startup()
        began = clock = time.perf_counter()
        last_mono = last_wall = None
        # Align UTC observation boundaries once. Subsequent cadence is monotonic.
        epoch0 = ((utc_ms()+999)//1000)*1000
        clock += max(0, (epoch0-utc_ms())/1000)
        time.sleep(max(0, clock-time.perf_counter()))
        tick = 0
        try:
            while not seconds or tick < seconds:
                if not get_meta(self.control,"desired", True):
                    break
                if self.writer.failed or not self.writer.is_alive():
                    raise RuntimeError("Observation writer unexpectedly stopped")
                mono, now = time.perf_counter(), utc_ms()
                discontinuity = detect_gap(last_wall,now,round((mono-(last_mono or mono))*1000))
                if discontinuity:
                    self.rows.append(discontinuity)
                    clock = mono
                    self.baselines.clear()
                    self.epochs.clear()
                    self.expected.clear()
                    for key in self.generations:
                        self.generations[key] += 1
                    self.snapshot_due = True
                last_mono,last_wall = mono,now
                if discontinuity or abs(now-(epoch0+tick*1000))>1500:
                    epoch0 = now-tick*1000
                epoch = epoch0 + tick*1000
                if tick % 3 == 0:
                    cfg = self.db.settings()
                    if cfg != self.cfg:
                        if any(cfg[k]!=self.cfg[k] for k in ("external","expected_gateway","expected_ssid",
                                                            "site_confirmed","devices","cloud_url","ipv6",
                                                            "cloud_status","ethernet_guid","wifi_guid",
                                                            "ethernet_network","wifi_network")):
                            self.baselines.clear()
                            self.epochs.clear()
                            self.expected.clear()
                            for key in self.generations:
                                self.generations[key] += 1
                            self.event(now,"probe_configuration_changed")
                        self.cfg = self.writer.cfg = cfg
                    if self.cfg["prevent_sleep"] != self.sleep_lock:
                        self.sleep_lock = runtime.awake(self.cfg["prevent_sleep"]) and self.cfg["prevent_sleep"]
                    self.equipment(now)
                lag_ms = round(max(0.0, time.perf_counter()-clock)*1000, 3)
                adapters = self.discover(utc_ms(), epoch, lag_ms)
                self.collect()
                enhanced = mono < self.capture_until
                if enhanced and (epoch//1000) % 2 and (
                        len(self.pending) > MAX_PENDING-12 or
                        any(j.kind=="tcp" for j,*_ in self.pending.values())):
                    # The optional retry never competes with an in-flight round.
                    # The regular two-second observation still owns its full cadence.
                    enhanced = False
                    self.extra_deferred += 1
                # Keep two-second internet epochs on even UTC seconds including at
                # minute boundaries. The loop itself remains monotonic.
                jobs = sorted(plan(epoch//1000,adapters,self.cfg,enhanced,self.snapshot_due),
                              key=lambda j:j.offset)
                self.snapshot_due = False
                for job in jobs:
                    delay = clock+job.offset-time.perf_counter()
                    if delay>0:
                        time.sleep(delay)
                    self.collect()
                    self.schedule(job, epoch, clock)
                self.collect()
                self.persist(now)
                tick += 1
                clock += 1.0
                delay = clock-time.perf_counter()
                if delay>0:
                    time.sleep(delay)
                elif delay < -1:
                    self.rows.append(gap(utc_ms(),"scheduler_overrun",late_ms=round(-delay*1000)))
                    clock = time.perf_counter()
        finally:
            if self.sleep_lock:
                runtime.awake(False)
            futures.wait(list(self.pending), timeout=6)
            self.collect()
            self.persist(utc_ms())
            self.writer.finish.set()
            self.writer.join(timeout=12)
            for pool in (self.pool,self.echo_pool,self.local_pool):
                pool.shutdown(wait=False,cancel_futures=True)
            self.control.close()
        return 0


def record(db: Database, seconds=None):
    with runtime.Lock(db.path.parent/"recorder.lock") as ours:
        if not ours:
            return 0
        from . import native
        try:
            from . import probes
        except ImportError:
            probes = None
            LOG.warning("External probe module unavailable")
        try:
            from .analysis import Engine
            engine = Engine(merge_seconds=db.settings()["merge_seconds"])
        except ImportError:
            engine = None
            LOG.warning("Incident analysis unavailable. Preserving raw observations.")
        return Recorder(db,native,probes,engine).loop(seconds)
