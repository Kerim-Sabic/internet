"""Offline scenarios: DNS, TLS, partial targets, devices, LAN/DHCP, VPN, Wi-Fi and equipment."""
from __future__ import annotations

from app.analysis import CONFIRMED, DEGRADED, INSUFFICIENT, RECOVERED
from tests.test_analysis_helpers import GW, TCP, Sim, sample


def test_scenario_dns_only_outage_while_tcp_works():
    def f(sim, tick):
        bad = 20 <= tick < 60
        sim.p["Ethernet"].dns = {k: "TIMEOUT" if bad else "SUCCESS" for k in sim.p["Ethernet"].dns}
    sim = Sim().run(80, f)
    inc = sim.one(domain="dns")
    assert inc["type"] == "dns_only" and inc["confidence"] == "CONFIRMED"
    assert not sim.incidents(domain="internet")
    assert inc["status"] == RECOVERED and inc["downtime_ms"] > 0


def test_scenario_single_resolver_failing_is_partial():
    def f(sim, tick):
        sim.p["Ethernet"].dns[GW] = "TIMEOUT" if tick >= 20 else "SUCCESS"
    sim = Sim().run(60, f)
    inc = sim.one(domain="dns")
    assert inc["type"] == "dns_resolver" and GW in inc["title"] and "gateway" in inc["title"]
    assert inc["downtime_ms"] == 0 and inc["contradictions"]


def test_scenario_general_outage_does_not_add_dns_incident():
    def f(sim, tick):
        bad = tick >= 20
        s = sim.p["Ethernet"]
        s.tcp = {t: "TIMEOUT" if bad else "SUCCESS" for t in TCP}
        s.dns = {k: "TIMEOUT" if bad else "SUCCESS" for k in s.dns}
    sim = Sim().run(60, f)
    assert sim.incidents(type="internet_path") and not sim.incidents(domain="dns")


def test_scenario_tls_failure_with_working_transport():
    def f(sim, tick):
        sim.p["Ethernet"].https = {"Google": "TLS_FAILURE" if tick >= 15 else "SUCCESS"}
    sim = Sim().run(80, f)
    inc = sim.one(domain="https")
    assert inc["type"] == "tls" and inc["status"] == CONFIRMED
    assert "TLS" in inc["title"]


def test_scenario_application_unexpected_response():
    def f(sim, tick):
        sim.p["Ethernet"].https = {"Google": "UNEXPECTED_RESPONSE" if tick >= 15 else "SUCCESS"}
    sim = Sim().run(80, f)
    assert sim.one(domain="https")["type"] == "application"


def test_scenario_partial_target_only_one_destination():
    def f(sim, tick):
        sim.p["Ethernet"].tcp = {t: "TIMEOUT" if (t == TCP[0] and tick >= 20) else "SUCCESS" for t in TCP}
    sim = Sim().run(50, f)
    inc = sim.one(type="partial_target")
    assert TCP[0] in inc["title"] and inc["downtime_ms"] == 0
    assert not sim.incidents(type="internet_path")


def test_scenario_pos_and_printer_unreachable_while_gateway_ok():
    def f(sim, tick):
        bad = tick >= 20
        sim.p["Ethernet"].devices = {"pos-1": ("TIMEOUT" if bad else "SUCCESS", "POS"),
                                     "printer-1": ("TIMEOUT" if bad else "SUCCESS", "Printer")}
    sim = Sim().run(60, f)
    pos, prn = sim.one(domain="pos"), sim.one(domain="printer")
    assert pos["status"] == CONFIRMED and pos["confidence"] == "STRONGLY SUPPORTED"
    assert "POS" in pos["title"] and "Printer" in prn["title"]
    assert any("router replies" in e for e in pos["evidence"])


def test_scenario_device_failure_under_gateway_outage_is_not_separate():
    def f(sim, tick):
        bad = tick >= 20
        s = sim.p["Ethernet"]
        s.gateway = "TIMEOUT" if bad else "SUCCESS"
        s.tcp = {t: "TIMEOUT" if bad else "SUCCESS" for t in TCP}
        s.devices = {"pos-1": ("TIMEOUT" if bad else "SUCCESS", "POS")}
    sim = Sim().run(60, f)
    assert sim.incidents(domain="gateway") and not sim.incidents(domain="pos")


def test_scenario_dhcp_self_assigned_after_valid_address():
    def f(sim, tick):
        s = sim.p["Ethernet"]
        if tick >= 20:
            s.site_state = "SELF_ASSIGNED_ADDRESS"
            s.address = "169.254.10.10"
    sim = Sim().run(40, f)
    inc = sim.one(domain="lan")
    assert inc["type"] == "dhcp" and inc["confidence"] == "CONFIRMED" and inc["downtime"]


def test_scenario_vpn_interference_is_insufficient_evidence():
    def f(sim, tick):
        if tick >= 10:
            sim.p["Ethernet"].site_state = "VPN_INTERFERENCE"
            sim.p["Ethernet"].vpn = True
            sim.p["Ethernet"].tcp = {t: "TIMEOUT" for t in TCP}
    sim = Sim().run(40, f)
    inc = sim.one(domain="system")
    assert inc["type"] == "vpn" and inc["status"] == INSUFFICIENT
    assert not sim.incidents(domain="internet"), "VPN-affected rows are not outage evidence"


def test_scenario_link_speed_reduction():
    def f(sim, tick):
        sim.p["Ethernet"].speed = 100 if tick >= 20 else 1000
    sim = Sim().run(40, f)
    inc = sim.one(type="speed_reduction")
    assert inc["status"] == DEGRADED and "100" in inc["evidence"][0] and inc["downtime_ms"] == 0


def test_scenario_wifi_weak_signal_and_roam_storm():
    def f(sim, tick):
        s = sim.p["Wi-Fi"]
        s.rssi = -82 if tick >= 30 else -55
        if tick % 20 == 0 and tick:
            s.bssid = "bb:bb" if s.bssid == "aa:aa" else "aa:aa"
    sim = Sim(paths=("Wi-Fi",)).run(120, f)
    assert sim.one(type="weak_signal")["domain"] == "wifi"
    assert sim.one(type="roam_storm")["status"] == DEGRADED


def test_scenario_wifi_drop_during_roam_mentions_roam():
    def f(sim, tick):
        s = sim.p["Wi-Fi"]
        if tick == 25:
            s.bssid = "bb:bb"
        s.link = not (26 <= tick < 30)
    sim = Sim(paths=("Wi-Fi",)).run(50, f)
    inc = sim.one(domain="wifi", type="wifi_link_loss")
    assert any("roam" in e for e in inc["evidence"])


def test_scenario_interface_errors_rising():
    def f(sim, tick):
        sim.p["Ethernet"].counter_errors = 25 if tick >= 20 else 0
    sim = Sim().run(60, f)
    assert sim.one(type="interface_errors")["domain"] == "ethernet"


def switch_row(t, delta, port=3):
    return sample(t, "System", "switch", str(port), "SUCCESS", verification="UNVERIFIED",
                  latency=None, port=port, error_delta=delta, link="up", site_state=None)


def router_row(t, los, wan):
    return sample(t, "System", "router", "router", "SUCCESS", verification="UNVERIFIED",
                  latency=None, los=los, wan=wan, site_state=None)


def test_scenario_switch_port_errors_near_ethernet_trouble_observation_only():
    def f(sim, tick):
        sim.p["Ethernet"].link = not (20 <= tick < 24)
        if tick == 40:
            sim.extra.append(switch_row(sim.t, 57))
        if tick == 70:
            sim.extra.append(switch_row(sim.t, 0))
    sim = Sim().run(60, f)
    inc = sim.one(domain="switch")
    assert inc["confidence"] == "PLAUSIBLE" and "near Ethernet trouble" in inc["title"]
    assert any("mapping" in m for m in inc["missing"]) and inc["downtime_ms"] == 0
    assert any("coincidence" in e for e in inc["evidence"])
    sim.run(20, f)
    done = sim.one(domain="switch")
    assert done["status"] == RECOVERED and done["first_recovery_ms"] == sim.at(70)


def test_scenario_switch_reading_aging_out_is_not_recovery():
    def f(sim, tick):
        sim.p["Ethernet"].link = not (20 <= tick < 24)
        if tick == 40:
            sim.extra.append(switch_row(sim.t, 57))
    sim = Sim().run(50, f)
    sim.p["Ethernet"].link = True
    for _ in range(31):
        sim.t += 60_000
        sim.feed(sim.rows(1), sim.t + 500)
    inc = sim.one(domain="switch")
    assert inc["status"] == INSUFFICIENT and inc["interrupted"] and not inc["confirmed_recovery_ms"]


def test_scenario_router_los_reading_is_observation_beside_shared_wan():
    def f(sim, tick):
        for p in ("Ethernet", "Wi-Fi"):
            sim.p[p].tcp = {t: "TIMEOUT" if 20 <= tick < 60 else "SUCCESS" for t in TCP}
        if tick == 24:
            sim.extra.append(router_row(sim.t, True, "disconnected"))
        if tick == 64:
            sim.extra.append(router_row(sim.t, False, "connected"))
    sim = Sim(paths=("Ethernet", "Wi-Fi")).run(90, f)
    los = sim.one(domain="router")
    assert los["type"] == "optical_loss" and los["confidence"] == "CONFIRMED"
    assert los["downtime"] is False and los["downtime_ms"] == 0, "readings never add downtime"
    assert "reading" in los["title"].lower()
    assert los["status"] == RECOVERED and los["first_recovery_ms"] == sim.at(64)
    wan = sim.one(domain="wan")
    assert wan["confidence"] == "STRONGLY SUPPORTED", "a location diagnosis is never CONFIRMED"
    assert any("LOS" in e for e in wan["evidence"]) and wan["downtime_ms"] == 40_000
    text = " ".join([wan["title"], wan["action"]] + wan["evidence"] + wan["alternatives"]).lower()
    assert "isp fault" not in text and "provider fault" not in text
    assert any("not proven" in m for m in wan["missing"])


def test_scenario_router_reading_aging_out_never_claims_recovery():
    def f(sim, tick):
        if tick == 5:
            sim.extra.append(router_row(sim.t, True, "disconnected"))
    sim = Sim().run(10, f)
    for _ in range(31):
        sim.t += 60_000
        sim.feed(sim.rows(1), sim.t + 500)
    los = sim.one(domain="router")
    assert los["status"] == INSUFFICIENT and los["interrupted"] and not los["confirmed_recovery_ms"]


def test_scenario_wrong_network_never_restaurant_downtime():
    def f(sim, tick):
        s = sim.p["Ethernet"]
        s.site_state = "WRONG_NETWORK"
        s.gateway = "TIMEOUT" if tick >= 10 else "SUCCESS"
    sim = Sim().run(40, f)
    assert not [i for i in sim.latest.values() if i["downtime_ms"]]
    assert not sim.incidents(domain="gateway")


def test_scenario_unconfirmed_site_is_not_downtime():
    def f(sim, tick):
        s = sim.p["Ethernet"]
        s.site = False
        s.tcp = {t: "TIMEOUT" if tick >= 20 else "SUCCESS" for t in TCP}
    sim = Sim().run(50, f)
    inc = sim.one(type="internet_path")
    assert inc["status"] == CONFIRMED and inc["downtime"] is False and inc["downtime_ms"] == 0


def test_scenario_unverified_and_baseline_less_failures_are_not_outages():
    sim = Sim()
    s = sim.p["Ethernet"]
    s.baseline = False
    s.tcp = {t: "TIMEOUT" for t in TCP}
    sim.run(40)
    assert not sim.incidents(status=CONFIRMED)
    inc = sim.one(domain="internet")
    assert inc["status"] == INSUFFICIENT and inc["confidence"] == "UNKNOWN" and not inc["downtime_ms"]
    sim2 = Sim()
    sim2.p["Ethernet"].verification = "UNVERIFIED"
    sim2.run(40, lambda sm, t: sm.p["Ethernet"].tcp.update({x: "TIMEOUT" for x in TCP}) if t >= 10 else None)
    assert not sim2.incidents(status=CONFIRMED)


def test_scenario_system_dns_only():
    def f(sim, tick):
        if tick % 5 == 0:
            sim.extra.append(sample(sim.t + 800, "System", "system_dns", "Windows",
                                    "DNS_FAILURE" if tick >= 20 else "SUCCESS", interval=5000,
                                    verification="UNVERIFIED", latency=30.0, site_state=None))
    sim = Sim().run(70, f)
    inc = sim.one(type="system_resolver")
    assert inc["domain"] == "dns" and inc["paths"] == ["System"]
