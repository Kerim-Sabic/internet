"""Small, bounded probe runner. Worker results are inert until validated by the scheduler."""
from __future__ import annotations

import os
import shutil
import time

import psutil

from .model import Result, Sample
from .policy import Job
from .timeutil import utc_ms


def host_health(root):
    usage = shutil.disk_usage(root)
    power = psutil.sensors_battery()
    mem = psutil.virtual_memory()
    return {"cpu": psutil.cpu_percent(interval=0.08), "memory": mem.percent,
            "available_memory":mem.available, "disk_free":usage.free,
            "disk_percent":round(usage.used*100/usage.total, 2),
            "battery":power.percent if power else None, "ac":power.power_plugged if power else None,
            "process_rss":psutil.Process().memory_info().rss, "pid":os.getpid()}


def dispatch(job: Job, native, probes, root, since_ms):
    adapter, args, kind = job.adapter, job.args, job.kind
    if kind in ("gateway", "device"):
        return native.icmp(adapter, *args, timeout=0.8)
    if kind in ("tcp","tcp6"):
        return probes.tcp(adapter, *args, timeout=1.35)
    if kind == "dns":
        return probes.dns(adapter, *args, timeout=1.8)
    if kind == "https":
        return probes.https(adapter, *args, timeout=5.0)
    if kind == "system_dns":
        return probes.system_dns(*args, timeout=2.0)
    if kind == "health":
        details = host_health(root)
    elif kind == "event_poll":
        details = {"events":native.events(since_ms)[:100]}
    elif kind == "route":
        details = native.route(adapter, *args)
        return Result("SUCCESS" if details.get("ok") else "PROBE_ERROR", None,
                      "PARTIALLY_VERIFIED" if details.get("ok") else "UNVERIFIED", details)
    elif kind == "wifi":
        details = native.wireless(adapter)
    elif kind == "counters":
        details = native.counters(adapter)
    else:
        raise ValueError("Unknown collector")
    error = details.get("error")
    if not details or error:
        return Result("PERMISSION_DENIED" if "denied" in str(error).lower() else "PROBE_ERROR",
                      details=details)
    return Result("SUCCESS", details=details)


def run(job, gen, requested, due, native, probes, root, since_ms):
    start = time.perf_counter_ns()
    wall = utc_ms()
    delay = max(0.0, start / 1e6 - due*1000)
    if delay > 950:
        result = Result("MONITORING_GAP", details={"reason":"scheduler delay"})
    else:
        try:
            result = dispatch(job, native, probes, root, since_ms)
        except PermissionError:
            result = Result("PERMISSION_DENIED", details={"error":"Access denied"})
        except Exception as e:
            result = Result("PROBE_ERROR", details={"error":type(e).__name__,
                                                   "code":getattr(e,"winerror", None)})
    elapsed = (time.perf_counter_ns()-start) / 1e6
    finished = utc_ms()
    details = {**job.extra, **result.details}
    if job.adapter:
        details.setdefault("guid", job.adapter.guid)
        details.update(requested_index=job.adapter.index, requested_guid=job.adapter.guid,
                       requested_source=job.adapter.address)
    return Sample(requested,wall,finished,round(elapsed,3),round(delay,3),job.path,job.kind,
                  job.target,result.outcome,result.verification,result.latency_ms,
                  details,job.period*1000,gen).to_dict()
