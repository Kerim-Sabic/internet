"""Integration with the recorder's real row builders, Writer.analyze and SQLite upserts (offline)."""
from __future__ import annotations

from app.analysis import CONFIRMED, Engine, RECOVERED
from app.model import Adapter, Sample
from app.monitor import gap, observation
from app.policy import quorum
from app.storage import Database
from app.writer import Writer

T0 = 1_767_100_000_000
ETH = Adapter("Ethernet", 11, "{GUID-ETH}", "Ethernet", "", True, "10.20.0.50", 24, "10.20.0.1",
              ("10.20.0.1",), 1000.0, "PARTIALLY_VERIFIED", {})


def link_row(t, adapter, up=True, gen=1, site_state="PARTIALLY_VERIFIED"):
    meta = adapter.to_dict()
    meta.update(adapter.details)
    meta.pop("details", None)
    meta.update(up=up, site=True, site_state=site_state if up else "DISCONNECTED",
                discovered_state=adapter.state)
    return observation(t, "link", adapter.path, meta, "SUCCESS" if up else "INTERFACE_UNAVAILABLE",
                       adapter.path, site_state if up else "DISCONNECTED", gen)


def tcp_row(t, target, outcome, gen=1):
    d = {"source": "10.20.0.50", "index": 11, "guid": "{GUID-ETH}", "epoch_ms": t,
         "site": True, "site_state": "PARTIALLY_VERIFIED"}
    return Sample(t, t + 50, t + 90, 40.0, 50.0, "Ethernet", "tcp", target, outcome, "VERIFIED",
                  12.0 if outcome == "SUCCESS" else None, d, 2000, gen, True).to_dict()


TARGETS = ("192.0.2.10", "198.51.100.10", "203.0.113.10")


def batch(t, up=True, internet=True, derived=True):
    rows = [link_row(t, ETH, up)]
    if up:
        group = [tcp_row(t, x, "SUCCESS" if internet else "TIMEOUT") for x in TARGETS]
        rows += group + [quorum(group, expected=TARGETS if derived else ())]
    return rows


def test_real_row_builders_drive_internet_incident():
    e = Engine()
    out = {}
    for i in range(0, 120, 2):
        t = T0 + i * 1000
        for u in e.feed(batch(t, internet=not 40 <= i < 70), t + 900):
            out[u["id"]] = u
    incs = [u for u in out.values() if u["type"] == "internet_path"]
    assert len(incs) == 1
    inc = incs[0]
    assert inc["status"] == RECOVERED and inc["confidence"] == "CONFIRMED"
    assert inc["downtime_ms"] == 30_000 and inc["downtime"]


def test_unusable_quorum_falls_back_to_raw_tcp():
    e = Engine()
    out = {}
    for i in range(0, 120, 2):
        t = T0 + i * 1000
        for u in e.feed(batch(t, internet=not 40 <= i < 70, derived=False), t + 900):
            out[u["id"]] = u
    assert [u for u in out.values() if u["type"] == "internet_path" and u["downtime_ms"] == 30_000]


def test_monitor_gap_rows_become_monitor_incidents():
    e = Engine()
    e.feed(batch(T0), T0 + 900)
    rows = [gap(T0 + 30_000, "scheduler_stall", wall_delta_ms=9000, monotonic_delta_ms=9000)]
    ups = e.feed(rows + batch(T0 + 30_000), T0 + 30_900)
    mon = [u for u in ups if u["domain"] == "monitoring"]
    assert mon and mon[0]["type"] == "stall" and mon[0]["downtime_ms"] == 0


def test_offsite_wrong_network_link_and_gateway_never_downtime():
    e = Engine()
    out = {}
    for i in range(60):
        t = T0 + i * 1000
        rows = [link_row(t, ETH, site_state="WRONG_NETWORK"),
                observation(t, "gateway", "10.20.0.1", {"site_state": "WRONG_NETWORK", "site": False},
                            "TIMEOUT" if i > 10 else "SUCCESS", "Ethernet", "WRONG_NETWORK", 1)]
        for u in e.feed(rows, t + 500):
            out[u["id"]] = u
    assert not [u for u in out.values() if u.get("downtime_ms")]
    assert not [u for u in out.values() if u["status"] == CONFIRMED]


def test_absent_wifi_adapter_never_creates_incident():
    e = Engine()
    absent = Adapter("Wi-Fi", state="DISCONNECTED", details={"absent": True, "pinned": False})
    ups = []
    for i in range(30):
        t = T0 + i * 1000
        ups += e.feed([link_row(t, absent, up=False)] + batch(t), t + 500)
    assert ups == []


def test_writer_analyze_returns_independent_copies():
    w = Writer(None, Engine(), {"merge_seconds": 120})
    got = []
    for i in range(0, 40, 2):
        t = T0 + i * 1000
        got += w.analyze(batch(t, internet=i < 10))
    assert got and w.analysis_errors == 0
    got[0]["evidence"].append("mutated")
    assert "mutated" not in str(w.engine.book.snapshot())


def test_incident_upserts_round_trip_through_sqlite(tmp_path):
    db = Database(tmp_path / "vera.db").initialize()
    e = Engine()
    for i in range(0, 100, 2):
        t = T0 + i * 1000
        for u in e.feed(batch(t, up=not 30 <= i < 50), t + 900):
            db.add_record("incident", u["start_ms"], u, record_id=u["id"])
    recs = db.records("incident")
    assert len(recs) == 1
    data = recs[0]["data"]
    assert data["status"] == RECOVERED and data["type"] == "ethernet_link_loss"
    assert data["first_failure_ms"] == T0 + 30_000 and data["first_recovery_ms"] == T0 + 50_000
