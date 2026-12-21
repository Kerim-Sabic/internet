"""Offline regression scenarios for app.analysis.Engine: core path outages and hysteresis."""
from __future__ import annotations

from app.analysis import CONFIRMED, DEGRADED, Engine, RECOVERED, RECOVERING, STATUSES
from tests.test_analysis_helpers import GW, IDX, SRC, T0, TCP, Sim, sample

REQUIRED = ("id", "title", "domain", "status", "confidence", "start_ms", "end_ms", "paths",
            "evidence", "missing", "action")


def internet_down(start, stop, path="Ethernet"):
    def f(sim, tick):
        bad = start <= tick < stop
        sim.p[path].tcp = {t: "TIMEOUT" if bad else "SUCCESS" for t in TCP}
    return f


def test_scenario_single_path_internet_outage_timing_and_downtime():
    sim = Sim().run(60, internet_down(20, 30))
    inc = sim.one(type="internet_path")
    for k in REQUIRED:
        assert k in inc
    assert inc["status"] == RECOVERED and inc["domain"] == "internet"
    assert inc["confidence"] == "CONFIRMED"
    assert inc["last_healthy_ms"] == sim.at(19) + 60
    assert inc["first_failure_ms"] == sim.at(20) + 60
    assert inc["start_ms"] == inc["first_failure_ms"]
    assert inc["first_recovery_ms"] == sim.at(30) + 60
    assert inc["end_ms"] == inc["first_recovery_ms"]
    assert inc["confirmed_recovery_ms"] > inc["first_recovery_ms"]
    assert inc["downtime_ms"] == 10_000
    assert inc["downtime_min_ms"] <= inc["downtime_ms"] <= inc["downtime_max_ms"]
    assert inc["start_uncertainty_ms"] == 1000 and inc["end_uncertainty_ms"] == 1000
    assert inc["paths"] == ["Ethernet"]
    assert any("router on Ethernet replied" in e and "not identified" in e for e in inc["evidence"])
    assert not any("break is beyond" in e for e in inc["evidence"])
    assert all(isinstance(i["status"], str) and i["status"] in STATUSES for i in sim.log)


def test_scenario_warning_precedes_confirmation():
    sim = Sim().run(40, internet_down(20, 40))
    statuses = [u["status"] for u in sim.log if u.get("type") in ("internet_loss", "internet_path")]
    assert statuses[0] == DEGRADED
    assert CONFIRMED in statuses
    first = [u for u in sim.log if u["status"] == DEGRADED][0]
    assert first["confirmed_ms"] is None and first["downtime_ms"] == 0


def test_scenario_single_lost_probe_creates_no_incident():
    sim = Sim().run(40, internet_down(10, 11))
    assert not [i for i in sim.latest.values() if i["domain"] == "internet"]


def test_scenario_microinterruption_preserved_not_confirmed():
    sim = Sim().run(40, internet_down(10, 12))
    inc = sim.one(domain="internet")
    assert inc["status"] == RECOVERED and inc["confirmed_ms"] is None
    assert inc["micro"] is True and inc["downtime_ms"] == 0
    assert inc["first_failure_ms"] == sim.at(10) + 60


def test_scenario_relapse_within_merge_window_reuses_incident():
    def f(sim, tick):
        bad = 10 <= tick < 20 or 50 <= tick < 58
        sim.p["Ethernet"].tcp = {t: "TIMEOUT" if bad else "SUCCESS" for t in TCP}
    sim = Sim(merge_seconds=120).run(90, f)
    inc = sim.one(type="internet_path")
    assert inc["relapses"] == 1 and inc["interruptions"] == 2
    assert inc["downtime_ms"] == 18_000
    assert inc["status"] == RECOVERED


def test_scenario_relapse_outside_window_is_new_incident():
    def f(sim, tick):
        bad = 10 <= tick < 20 or 60 <= tick < 70
        sim.p["Ethernet"].tcp = {t: "TIMEOUT" if bad else "SUCCESS" for t in TCP}
    sim = Sim(merge_seconds=10).run(100, f)
    assert len(sim.incidents(type="internet_path")) == 2


def test_scenario_failure_during_recovering_is_same_episode():
    def f(sim, tick):
        bad = 10 <= tick < 20 or tick == 21
        sim.p["Ethernet"].tcp = {t: "TIMEOUT" if bad else "SUCCESS" for t in TCP}
    sim = Sim().run(50, f)
    inc = sim.one(type="internet_path")
    assert inc["relapses"] >= 1 and inc["status"] == RECOVERED
    assert RECOVERING in [u["status"] for u in sim.log]


def test_scenario_link_loss_absorbs_gateway_and_internet():
    def f(sim, tick):
        sim.p["Ethernet"].link = not (20 <= tick < 35)
    sim = Sim().run(60, f)
    inc = sim.one(domain="ethernet")
    assert inc["type"] == "ethernet_link_loss" and inc["confidence"] == "CONFIRMED"
    assert inc["first_failure_ms"] == sim.at(20) and inc["last_healthy_ms"] == sim.at(19)
    assert inc["first_recovery_ms"] == sim.at(35)
    assert inc["downtime_ms"] == 15_000 and inc["status"] == RECOVERED
    assert not sim.incidents(domain="internet") and not sim.incidents(domain="gateway")


def test_scenario_link_flap_single_sample_is_preserved():
    def f(sim, tick):
        sim.p["Ethernet"].link = tick != 20
    sim = Sim().run(40, f)
    inc = sim.one(domain="ethernet")
    assert inc["status"] == RECOVERED and inc["micro"] and inc["downtime_ms"] == 1000


def test_scenario_adapter_absent_from_start_is_not_an_outage():
    sim = Sim(paths=("Ethernet", "Wi-Fi"))
    sim.p["Wi-Fi"].link = False
    sim.p["Wi-Fi"].absent = True
    sim.run(40)
    assert not sim.latest


def test_scenario_dock_removed_after_up():
    def f(sim, tick):
        gone = 20 <= tick < 30
        sim.p["Ethernet"].link = not gone
        sim.p["Ethernet"].absent = gone
    sim = Sim().run(50, f)
    inc = sim.one(domain="ethernet")
    assert inc["type"] == "dock_removed" and "dock" in inc["title"].lower()


def test_scenario_gateway_unreachable_confirmed_by_internet():
    def f(sim, tick):
        bad = 20 <= tick < 40
        sim.p["Ethernet"].gateway = "TIMEOUT" if bad else "SUCCESS"
        sim.p["Ethernet"].tcp = {t: "TIMEOUT" if bad else "SUCCESS" for t in TCP}
    sim = Sim().run(60, f)
    inc = sim.one(domain="gateway")
    assert inc["type"] == "gateway_unreachable" and inc["confidence"] == "CONFIRMED"
    assert not sim.incidents(type="internet_path")
    assert inc["downtime_ms"] == 20_000


def test_scenario_gateway_icmp_only_is_not_downtime():
    def f(sim, tick):
        sim.p["Ethernet"].gateway = "TIMEOUT" if tick >= 20 else "SUCCESS"
    sim = Sim().run(40, f)
    inc = sim.one(domain="gateway")
    assert inc["type"] == "gateway_icmp" and inc["status"] == DEGRADED
    assert inc["confidence"] == "WEAK EVIDENCE" and inc["downtime_ms"] == 0
    assert inc["contradictions"]


def test_scenario_shared_wan_suspected_never_isp_confirmed():
    def f(sim, tick):
        for p in ("Ethernet", "Wi-Fi"):
            sim.p[p].tcp = {t: "TIMEOUT" if 20 <= tick < 50 else "SUCCESS" for t in TCP}
    sim = Sim(paths=("Ethernet", "Wi-Fi")).run(70, f)
    inc = sim.one(domain="wan")
    assert inc["paths"] == ["Ethernet", "Wi-Fi"] and inc["confidence"] == "STRONGLY SUPPORTED"
    assert "suspected" in inc["title"].lower()
    text = " ".join([inc["title"], inc["action"]] + inc["evidence"]).lower()
    assert "isp fault" not in text and "provider fault" not in text
    assert any("not proven" in m for m in inc["missing"])
    assert inc["type"] == "dual_path_internet" and inc["same_gateway_address"] is True
    assert any("does not show one physical router" in e for e in inc["evidence"])
    assert not sim.incidents(type="internet_path"), "per-path incidents must be absorbed"
    assert inc["downtime_ms"] == 30_000


def test_scenario_two_paths_not_independent_are_not_compared():
    def f(sim, tick):
        for p in ("Ethernet", "Wi-Fi"):
            sim.p[p].tcp = {t: "TIMEOUT" if 20 <= tick < 50 else "SUCCESS" for t in TCP}
    sim = Sim(paths=("Ethernet", "Wi-Fi"))
    sim.p["Wi-Fi"].index = IDX["Ethernet"]
    sim.p["Wi-Fi"].source = SRC["Ethernet"]
    sim.run(40, f)
    assert not sim.incidents(domain="wan")
    incs = sim.incidents(type="internet_path")
    assert incs and all(any("not proven independent" in m for m in i["missing"]) for i in incs)


def test_scenario_path_specific_outage_other_path_works():
    sim = Sim(paths=("Ethernet", "Wi-Fi")).run(50, internet_down(20, 50, "Ethernet"))
    inc = sim.one(type="internet_path")
    assert inc["paths"] == ["Ethernet"] and not sim.incidents(domain="wan")


def test_required_fields_and_json_safe():
    import json
    sim = Sim().run(50, internet_down(20, 30))
    for u in sim.log:
        json.dumps(u)
        assert isinstance(u["evidence"], list) and isinstance(u["missing"], list)
        assert u["id"].startswith("inc-")
