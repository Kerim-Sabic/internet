"""Scenarios using the exact app.monitor row shapes: point gap markers, elapsed/delay, health."""
from __future__ import annotations

from app.analysis import Engine
from app.analysis.stats import gap_interval
from app.model import Sample
from tests.test_analysis_helpers import T0, TCP, Sim, sample


def marker(t, category, **d):
    """Same shape as app.monitor.gap(): point observation, outcome MONITORING_GAP."""
    return Sample(t, t, t, 0, 0, "System", "gap", "monitor", "MONITORING_GAP", "UNVERIFIED", None,
                  {"category": category, **d}, 1000, 0, False).to_dict()


def health(t, cpu=10.0, memory=40.0, ac=True):
    return Sample(t, t, t + 90, 90.0, 0.0, "System", "health", "monitor", "SUCCESS", "UNVERIFIED",
                  None, {"cpu": cpu, "memory": memory, "available_memory": 1, "disk_free": 1,
                         "disk_percent": 50.0, "battery": 80, "ac": ac, "process_rss": 1, "pid": 1},
                  10000, 0, True).to_dict()


def test_gap_interval_shapes():
    t = T0
    assert gap_interval(marker(t, "restart", previous_ms=t - 60_000)) == (t - 60_000, t)
    assert gap_interval(marker(t, "recording_resumed", previous_ms=t - 5000)) == (t - 5000, t)
    assert gap_interval(marker(t, "scheduler_stall", wall_delta_ms=8899, monotonic_delta_ms=8903)) == (t - 7903, t)
    assert gap_interval(marker(t, "clock_adjustment", wall_delta_ms=3_601_000,
                               monotonic_delta_ms=1000)) == (t, t)
    assert gap_interval(marker(t, "scheduler_overrun", late_ms=2261)) == (t - 2261, t)
    assert gap_interval(marker(t, "worker_error", error="ValueError", kind="tcp")) == (t, t)


def test_scenario_clock_adjustment_is_step_note_not_unknown_time():
    def f(sim, tick):
        sim.p["Ethernet"].tcp = {x: "TIMEOUT" if tick >= 10 else "SUCCESS" for x in TCP}
        if tick == 25:
            sim.extra.append(marker(sim.t, "clock_adjustment", wall_delta_ms=3_601_000,
                                    monotonic_delta_ms=1000))
    sim = Sim().run(30, f)
    step = sim.one(type="clock_step")
    assert step["start_ms"] == step["end_ms"] and step["downtime_ms"] == 0
    assert any("forward" in e and "monotonic" in e for e in step["evidence"])
    out = sim.one(type="internet_path")
    assert out["unknown_ms"] == 0
    assert any("durations spanning the adjustment are approximate" in m for m in out["missing"])


def test_scenario_point_fault_marker_has_no_span_and_does_not_delay_recovery():
    def f(sim, tick):
        sim.p["Ethernet"].tcp = {x: "TIMEOUT" if 10 <= tick < 20 else "SUCCESS" for x in TCP}
        if tick == 21:
            sim.extra.append(marker(sim.t, "worker_error", error="ValueError", kind="tcp"))
    a = Sim().run(40, f)
    fault = a.one(type="monitor_fault")
    assert fault["title"] == "Probe worker error" and fault["start_ms"] == fault["end_ms"]
    b = Sim().run(40, lambda sim, tick: sim.p["Ethernet"].tcp.update(
        {x: "TIMEOUT" if 10 <= tick < 20 else "SUCCESS" for x in TCP}))
    assert a.one(type="internet_path")["confirmed_recovery_ms"] == b.one(type="internet_path")["confirmed_recovery_ms"]


def test_scenario_restart_and_stopped_recording_markers():
    def f(sim, tick):
        if tick == 10:
            sim.extra.append(marker(sim.t, "restart", previous_ms=sim.t - 120_000))
        if tick == 40:
            sim.extra.append(marker(sim.t, "recording_resumed", previous_ms=sim.t - 600_000))
    sim = Sim().run(50, f)
    r = sim.one(type="restart")
    assert r["end_ms"] - r["start_ms"] == 120_000 and r["downtime_ms"] == 0
    stopped = sim.one(type="not_recording")
    assert stopped["end_ms"] - stopped["start_ms"] == 600_000 and stopped["downtime_ms"] == 0


def test_scenario_wall_clock_moving_during_probe_is_not_failure_evidence():
    e = Engine()
    out = []
    for i in range(40):
        t = T0 + i * 1000
        rows = []
        for x in TCP:
            r = sample(t, "Ethernet", "tcp", x, "SUCCESS" if i < 10 else "TIMEOUT")
            if i >= 10:
                r["finished_ms"] = r["started_ms"] + 30 + 60_000   # wall moved; elapsed 30 ms
            rows.append(r)
        out += e.feed(rows, t + 500)
    assert not [u for u in out if u["domain"] == "internet"]
    assert e.stats["clock_suspect"] >= 60


def test_scenario_late_starts_raise_monitor_finding():
    def f(sim, tick):
        if tick >= 10:
            for _ in range(2):
                r = sample(sim.t, "Ethernet", "gateway", "10.20.0.1", "SUCCESS",
                           verification="PARTIALLY_VERIFIED")
                r["delay_ms"] = 4500.0
                sim.extra.append(r)
    sim = Sim().run(20, f)
    inc = sim.one(type="workers_busy")
    assert inc["domain"] == "monitoring" and inc["downtime_ms"] == 0


def test_scenario_computer_load_from_health_weakens_latency_finding():
    def f(sim, tick):
        sim.p["Ethernet"].tcp_ms = 12.0 + (tick % 3) * 0.5 if tick < 120 else 95.0
        if tick % 10 == 0:
            sim.extra.append(health(sim.t, cpu=97.0 if tick >= 120 else 8.0))
    sim = Sim().run(170, f)
    load = sim.one(type="computer_load")
    assert load["domain"] == "monitoring" and "97%" in load["evidence"][0]
    lat = sim.one(type="latency_shift")
    assert lat["confidence"] == "WEAK EVIDENCE"
    assert any("may be local" in m for m in lat["missing"])


def test_scenario_normal_health_rows_raise_nothing():
    def f(sim, tick):
        if tick % 10 == 0:
            sim.extra.append(health(sim.t))
    assert not Sim().run(60, f).latest


def test_scenario_nearby_stall_pairs_merge_without_counting_observed_time():
    # Real shape: scheduler_overrun and scheduler_stall markers at the same instant, twice, 11 s apart.
    def f(sim, tick):
        if tick == 20:
            sim.extra += [marker(sim.t, "scheduler_overrun", late_ms=2261),
                          marker(sim.t, "scheduler_stall", wall_delta_ms=3260, monotonic_delta_ms=3261)]
        if tick == 31:
            sim.extra += [marker(sim.t, "scheduler_overrun", late_ms=7903),
                          marker(sim.t, "scheduler_stall", wall_delta_ms=8899, monotonic_delta_ms=8903)]
    sim = Sim().run(40, f)
    inc = sim.one(type="stall")
    assert inc["start_ms"] == sim.at(20) - 2261 and inc["end_ms"] == sim.at(31)
    assert inc["unknown_ms"] == 2261 + 7903
