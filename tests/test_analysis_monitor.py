"""Offline scenarios: monitor faults, ordering, determinism, latency baseline and bounded memory."""
from __future__ import annotations

import copy
import time

from app.analysis import CONFIRMED, DEGRADED, Engine, INSUFFICIENT, RECOVERED
from tests.test_analysis_helpers import T0, TCP, Sim, sample


def gap_row(t, category, **d):
    return sample(t, "System", "gap", "monitor", "MONITORING_GAP", verification="UNVERIFIED",
                  latency=None, baseline=False, category=category, site_state=None, **d)


def test_scenario_monitoring_gap_is_monitor_fault_not_downtime():
    def f(sim, tick):
        if tick == 30:
            sim.extra.append(gap_row(sim.t, "scheduler_stall", wall_delta_ms=8000, monotonic_delta_ms=8000))
    sim = Sim().run(40, f)
    inc = sim.one(domain="monitoring")
    assert inc["type"] == "stall" and inc["status"] == RECOVERED
    # Point marker: 8 s between loop iterations = 7 s unobserved (one nominal 1 s tick subtracted).
    assert inc["downtime_ms"] == 0 and inc["end_ms"] - inc["start_ms"] == 7000
    assert not sim.incidents(domain="internet")


def test_scenario_gap_inside_outage_counts_unknown_not_downtime():
    def f(sim, tick):
        sim.p["Ethernet"].tcp = {t: "TIMEOUT" if 10 <= tick < 40 else "SUCCESS" for t in TCP}
        if tick == 25:
            sim.extra.append(gap_row(sim.t, "scheduler_stall", wall_delta_ms=5000, monotonic_delta_ms=5000))
    sim = Sim().run(60, f)
    inc = sim.one(type="internet_path")
    assert inc["unknown_ms"] == 4000
    assert inc["downtime_ms"] == 30_000 - 4000
    assert any("unknown, not downtime" in m for m in inc["missing"])


def test_scenario_power_gap_titled_as_power():
    def f(sim, tick):
        if tick == 20:
            sim.extra.append(sample(sim.t - 3000, "System", "event", "power", "SUCCESS",
                                    verification="UNVERIFIED", latency=None, category="power",
                                    provider="Microsoft-Windows-Kernel-Power", event_id=42))
        if tick == 21:
            sim.extra.append(gap_row(sim.t, "restart", previous_ms=sim.t - 60_000))
    sim = Sim().run(30, f)
    inc = sim.one(domain="power")
    assert inc["type"] == "power" and inc["end_ms"] - inc["start_ms"] == 60_000


def test_scenario_clock_step_backwards_is_monitor_fault():
    sim = Sim().run(10)
    sim.feed(sim.rows(10), sim.t - 3_600_000)
    inc = sim.one(type="clock_step")
    assert inc["domain"] == "monitoring" and inc["downtime_ms"] == 0


def test_scenario_live_stall_then_resume():
    sim = Sim().run(10)
    sim.idle(30)
    inc = sim.one(type="stall")
    assert inc["status"] == INSUFFICIENT and inc["confidence"] == "CONFIRMED"
    sim.run(5)
    assert sim.one(type="stall")["status"] == RECOVERED


def test_scenario_outage_then_checks_stop_is_never_claimed_recovered():
    def f(sim, tick):
        sim.p["Ethernet"].tcp = {t: "TIMEOUT" for t in TCP} if tick >= 10 else {t: "SUCCESS" for t in TCP}
    sim = Sim(unresolved_seconds=60).run(30, f)
    assert sim.one(type="internet_path")["status"] == CONFIRMED
    sim.idle(30)
    mid = sim.one(type="internet_path")
    assert mid["status"] == INSUFFICIENT and mid["confirmed_recovery_ms"] is None
    sim.idle(60)
    end = sim.one(type="internet_path")
    assert end["status"] == INSUFFICIENT and end["interrupted"]
    assert end["end_ms"] == end["last_failure_ms"] and not end.get("confirmed_recovery_ms")
    assert RECOVERED not in [u["status"] for u in sim.log if u.get("type") == "internet_path"]


def test_scenario_out_of_order_completions_same_result():
    def f(sim, tick):
        sim.p["Ethernet"].tcp = {t: "TIMEOUT" if 20 <= tick < 30 else "SUCCESS" for t in TCP}
    a = Sim().run(50, f)
    b = Sim().run(50, f, shuffle=True)
    strip = lambda s: sorted((i["type"], i["status"], i["start_ms"], i["end_ms"], i["downtime_ms"])
                             for i in s.latest.values())
    assert strip(a) == strip(b)


def test_scenario_late_row_never_rewinds_state():
    e = Engine()
    rows = [sample(T0 + i * 1000, "Ethernet", "internet", "multi", "SUCCESS", site_state=None)
            for i in range(10)]
    e.feed(rows, T0 + 10_000)
    late = sample(T0 + 2000, "Ethernet", "internet", "multi", "NETWORK_UNREACHABLE", site_state=None)
    assert e.feed([late], T0 + 11_000) == []
    assert e.stats["late"] == 1


def test_scenario_deterministic_ids_and_output():
    def f(sim, tick):
        sim.p["Ethernet"].tcp = {t: "TIMEOUT" if 20 <= tick < 30 else "SUCCESS" for t in TCP}
        sim.p["Ethernet"].link = tick != 45
    a, b = Sim().run(70, f), Sim().run(70, f)
    assert a.log == b.log and a.log


def test_scenario_latency_shift_is_degraded_never_failure():
    def f(sim, tick):
        sim.p["Ethernet"].tcp_ms = 12.0 + (tick % 3) * 0.5 if tick < 120 else 95.0
    sim = Sim().run(160, f)
    inc = sim.one(type="latency_shift")
    assert inc["status"] == DEGRADED and inc["downtime_ms"] == 0
    assert not sim.incidents(status=CONFIRMED)


def test_scenario_jitter_spikes_do_not_trigger_latency_incident():
    def f(sim, tick):
        sim.p["Ethernet"].tcp_ms = 400.0 if tick % 37 == 0 and tick else 12.0
    sim = Sim().run(200, f)
    assert not sim.incidents(type="latency_shift")


def test_scenario_input_rows_not_mutated_and_garbage_tolerated():
    e = Engine()
    rows = [sample(T0, "Ethernet", "tcp", TCP[0], "SUCCESS"), {"kind": "tcp"}, "junk", {}]
    snap = copy.deepcopy(rows)
    e.feed(rows, T0 + 1000)
    assert rows == snap


def test_bounded_memory_over_three_simulated_weeks():
    e = Engine()
    step = 60_000
    t = T0
    started = time.perf_counter()
    for i in range(3 * 7 * 24 * 60):
        bad = i % 97 < 3
        rows = [sample(t, "Ethernet", "link", "Ethernet", "SUCCESS", up=True, latency=None,
                       interval=step, address="10.20.0.50", gateway="10.20.0.1", speed_mbps=1000),
                sample(t, "Ethernet", "internet", "multi", "NETWORK_UNREACHABLE" if bad else "SUCCESS",
                       interval=step, site_state=None),
                sample(t, "Ethernet", "tcp", f"198.51.100.{i % 400}", "SUCCESS", interval=step)]
        e.feed(rows, t + 500)
        t += step
    elapsed = time.perf_counter() - started
    assert len(e.trackers) <= 256
    assert len(e.book.closed) <= 64 and len(e.book.open) <= 8
    assert len(e.events) <= 96
    for inc in e.book.closed:
        assert len(inc.data["runs"]) <= 33
        assert len(inc.data.get("evidence", [])) <= 12
    assert elapsed < 60, elapsed


def test_many_flaps_keep_incident_bounded():
    def f(sim, tick):
        sim.p["Ethernet"].link = tick % 6 != 0
    sim = Sim(merge_seconds=120).run(1200, f)
    inc = sim.one(domain="ethernet")
    assert inc["relapses"] > 50
    assert len(inc["runs"]) <= 33 and len(inc["evidence"]) <= 12


def test_scenario_adjacent_overrun_and_stall_merge_into_one_gap():
    def f(sim, tick):
        if tick == 20:
            sim.extra.append(gap_row(sim.t, "scheduler_overrun", late_ms=2261))
        if tick == 21:
            sim.extra.append(gap_row(sim.t, "scheduler_stall", wall_delta_ms=3260, monotonic_delta_ms=3260))
    sim = Sim().run(30, f)
    inc = sim.one(domain="monitoring")
    assert inc["start_ms"] == sim.at(20) - 2261 and inc["end_ms"] == sim.at(21)
    assert inc["downtime_ms"] == 0
