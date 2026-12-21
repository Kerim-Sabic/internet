"""Regression scenarios against costly false positives: refusals, single destinations,
stale or mismatched cross-path evidence, identity changes and the confirmed-site flag."""
from __future__ import annotations

from app.analysis import CONFIRMED, Engine, INSUFFICIENT, RECOVERED
from tests.test_analysis_helpers import IDX, SRC, T0, TCP, Sim, sample


def set_tcp(path, mapping_fn):
    def f(sim, tick):
        sim.p[path].tcp = {t: mapping_fn(t, tick) for t in TCP}
    return f


def test_scenario_all_refused_never_internet_outage_even_if_quorum_says_down():
    # The simulator's quorum row reports NETWORK_UNREACHABLE for any all-failed epoch, like a
    # lenient quorum would. The engine re-checks raw rows of the same epoch and rejects it.
    sim = Sim().run(60, set_tcp("Ethernet", lambda t, k: "CONNECTION_REFUSED" if k >= 20 else "SUCCESS"))
    assert not sim.incidents(type="internet_path") and not sim.incidents(type="internet_loss")
    refused = sim.incidents(type="target_refused")
    assert len(refused) == 3 and all(i["downtime_ms"] == 0 for i in refused)
    assert all(any("does not show an Internet outage" in m for m in i["missing"]) for i in refused)
    assert sim.engine.stats["quorum_rejected"] > 0


def test_scenario_refusal_mixed_with_timeouts_never_infers_outage():
    def f(t, k):
        if k < 20:
            return "SUCCESS"
        return "CONNECTION_REFUSED" if t == TCP[0] else "TIMEOUT"
    sim = Sim().run(60, set_tcp("Ethernet", f))
    assert not sim.incidents(type="internet_path") and not sim.incidents(type="internet_loss")
    assert len(sim.incidents(type="target_refused")) == 1
    assert len(sim.incidents(type="partial_target")) == 2, "per-target diagnostics are kept"
    assert not [i for i in sim.latest.values() if i["downtime_ms"]]


def test_scenario_raw_fallback_refusal_mixed_never_outage():
    sim = Sim()
    sim.quorum = False
    sim.run(60, set_tcp("Ethernet", lambda t, k: "SUCCESS" if k < 20 else
                        ("CONNECTION_REFUSED" if t == TCP[0] else "TIMEOUT")))
    assert not sim.incidents(type="internet_path") and not sim.incidents(type="internet_loss")


def test_scenario_raw_fallback_single_destination_is_not_aggregate():
    sim = Sim()
    sim.quorum = False
    s = sim.p["Ethernet"]
    s.tcp = {TCP[0]: "SUCCESS"}
    sim.run(20)
    sim.run(40, lambda sm, k: sm.p["Ethernet"].tcp.update({TCP[0]: "TIMEOUT"}))
    assert not sim.incidents(type="internet_path")
    inc = sim.one(type="partial_target")
    assert inc["status"] == CONFIRMED and inc["downtime_ms"] == 0 and inc["downtime"] is False
    assert any("does not establish an Internet outage" in m for m in inc["missing"])


def test_scenario_raw_fallback_two_unanswered_destinations_is_outage_but_not_confirmed():
    sim = Sim()
    sim.quorum = False
    sim.run(60, set_tcp("Ethernet", lambda t, k: "TIMEOUT" if 20 <= k < 40 else "SUCCESS"))
    inc = sim.one(type="internet_path")
    assert inc["confidence"] == "STRONGLY SUPPORTED"
    assert any("raw destination checks" in m for m in inc["missing"])
    assert inc["status"] == RECOVERED and inc["downtime_ms"] == 20_000


def test_scenario_quorum_without_same_epoch_raw_rows_is_rejected():
    e = Engine()
    out = []
    for i in range(30):
        t = T0 + i * 1000
        outcome = "SUCCESS" if i < 10 else "NETWORK_UNREACHABLE"
        row = sample(t, "Ethernet", "internet", "multi", outcome, epoch_ms=t, session="s1",
                     site_state=None)
        out += e.feed([row], t + 500)
    assert not [u for u in out if u["status"] == CONFIRMED]
    assert e.stats["quorum_rejected"] >= 20


def dual(sim_kw=None, **wifi):
    sim = Sim(paths=("Ethernet", "Wi-Fi"), **(sim_kw or {}))
    for k, v in wifi.items():
        setattr(sim.p["Wi-Fi"], k, v)
    def f(sm, tick):
        for p in ("Ethernet", "Wi-Fi"):
            sm.p[p].tcp = {t: "TIMEOUT" if 20 <= tick < 50 else "SUCCESS" for t in TCP}
    return sim.run(60, f)


def test_scenario_same_guid_on_both_paths_is_not_compared():
    sim = dual(guid="guid-Ethernet")
    assert not sim.incidents(domain="wan")
    assert all(any("same adapter GUID" in m for m in i["missing"])
               for i in sim.incidents(type="internet_path"))


def test_scenario_same_index_and_source_is_not_compared():
    sim = dual(index=IDX["Ethernet"], source=SRC["Ethernet"])
    assert not sim.incidents(domain="wan")


def manual_dual(eth_epoch_shift=0, wifi_session="s1", epochs=True, wifi_time_shift=0):
    """Hand-built rows for both paths: quorum rows plus raw rows, per one-second epoch."""
    e = Engine()
    latest = {}
    for i in range(60):
        t = T0 + i * 1000
        rows = []
        for path, shift, sess in (("Ethernet", eth_epoch_shift, "s1"), ("Wi-Fi", 0, wifi_session)):
            tt = t + (wifi_time_shift if path == "Wi-Fi" else 0)
            ep = {"epoch_ms": t + shift, "session": sess} if epochs else {}
            bad = i >= 20
            for tg in TCP:
                rows.append(sample(tt, path, "tcp", tg, "TIMEOUT" if bad else "SUCCESS", **ep))
            rows.append(sample(tt + 60, path, "internet", "multi",
                               "NETWORK_UNREACHABLE" if bad else "SUCCESS", site_state=None, **ep))
        for u in e.feed(rows, t + 900):
            latest[u["id"]] = u
    return list(latest.values())


def test_scenario_shared_requires_same_epoch_when_supplied():
    assert [i for i in manual_dual() if i["domain"] == "wan"]
    assert not [i for i in manual_dual(eth_epoch_shift=500) if i["domain"] == "wan"]


def test_scenario_shared_requires_same_session_when_supplied():
    incs = manual_dual(wifi_session="s2")
    assert not [i for i in incs if i["domain"] == "wan"]
    assert any(any("different recorder sessions" in m for m in i["missing"])
               for i in incs if i["type"] == "internet_path")


def test_scenario_shared_without_epoch_needs_tight_alignment():
    assert [i for i in manual_dual(epochs=False) if i["domain"] == "wan"]
    assert not [i for i in manual_dual(epochs=False, wifi_time_shift=1900) if i["domain"] == "wan"]


def test_scenario_same_gateway_address_never_claims_shared_router():
    sim = dual()
    inc = sim.one(domain="wan")
    text = " ".join([inc["title"], inc["action"]] + inc["evidence"] + inc["alternatives"]).lower()
    for claim in ("same router:", "shared forwarding", "the break is", "isp fault", "provider fault"):
        assert claim not in text
    assert inc["confidence"] == "STRONGLY SUPPORTED"
    assert any("inferred, not observed" in m for m in inc["missing"])


def test_scenario_generation_change_ends_episode_unresolved_not_recovered():
    def f(sm, tick):
        sm.p["Ethernet"].tcp = {t: "TIMEOUT" if tick >= 20 else "SUCCESS" for t in TCP}
        if tick == 35:
            sm.p["Ethernet"].generation = 2      # DHCP / adapter identity change
            sm.p["Ethernet"].tcp = {t: "SUCCESS" for t in TCP}
    sim = Sim()
    sim.run(36, f)
    sim.run(20, lambda sm, k: None)
    inc = sim.one(type="internet_path")
    assert inc["status"] == INSUFFICIENT and inc["interrupted"]
    assert not inc["confirmed_recovery_ms"]
    assert any("identity or recorder session changed" in m for m in inc["missing"])


def test_scenario_old_losses_do_not_carry_over_identity_change():
    def f(sm, tick):
        s = sm.p["Ethernet"]
        if tick == 30:
            s.generation = 2
        # one loss just before and one just after the change: never two in a row
        s.tcp = {t: "TIMEOUT" if tick in (29, 31) else "SUCCESS" for t in TCP}
    sim = Sim().run(60, f)
    assert not sim.incidents(domain="internet")


def test_scenario_failure_after_session_change_is_new_incident_not_relapse():
    def f(sm, tick):
        sm.p["Ethernet"].tcp = {t: "TIMEOUT" if (10 <= tick < 20 or 40 <= tick < 50) else "SUCCESS"
                                for t in TCP}
        if tick == 30:
            sm.session = "session-b"
    sim = Sim(merge_seconds=120).run(70, f)
    incs = sim.incidents(type="internet_path")
    assert len(incs) == 2 and all(i["relapses"] == 0 for i in incs)


def test_scenario_site_false_link_loss_not_restaurant_downtime():
    def f(sm, tick):
        sm.p["Ethernet"].site = False
        sm.p["Ethernet"].link = not (20 <= tick < 30)
    sim = Sim().run(40, f)
    inc = sim.one(domain="ethernet")
    assert inc["downtime"] is False and inc["downtime_ms"] == 0


def test_scenario_mixed_site_flags_are_not_counted():
    def f(sm, tick):
        sm.p["Ethernet"].tcp = {t: "TIMEOUT" if tick >= 20 else "SUCCESS" for t in TCP}
        sm.p["Ethernet"].site = tick < 25     # flag drops during the outage
    sim = Sim().run(50, f)
    inc = sim.one(type="internet_path")
    assert inc["downtime"] is False and inc["downtime_ms"] == 0
    assert any("Not counted as restaurant downtime" in m for m in inc["missing"])
