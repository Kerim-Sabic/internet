"""Equipment evidence logic: parsing, exact deltas, discontinuities, redaction, correlation.

Fixture data only; no network, no equipment, no sleeps.
"""
from __future__ import annotations

import json

import pytest

from app.equipment import evidence, hardware, ocr
from app.equipment import router as rt
from app.equipment import switch as sw
from app.equipment.common import (fmt_ratio, ip_class, parse_count, parse_duration, parse_local_datetime,
                                  redact, sanitize_note)

T0 = 1_797_800_000_000          # 2026-12-22 (UTC ms), fixture time
MIN = 60_000
H = 3_600_000

PASTE = (
    "Port Statistics\n"
    "Port\tStatus\tLink Status\tTxGoodPkt\tTxBadPkt\tRxGoodPkt\tRxBadPkt\n"
    "port 1\tEnable\t1000M Full\t1204331\t0\t998120\t3\n"
    "port 2\tEnable\t100M Full\t5512\t0\t4410\t0\n"
    "port 3\tEnable\tLink Down\t0\t0\t0\t0\n"
    "port 4\tDisable\tLink Down\t0\t0\t0\t0\n"
    "port 5\tEnable\tLink Down\t0\t0\t0\t0\n"
    "Clear\tRefresh\n"
)


def reading(port, link="up", speed=1000, tg=0, tb=0, rg=0, rb=0, admin="enabled"):
    return sw.PortReading(port=port, admin=admin, link=link, speed_mbps=speed if link == "up" else None,
                          duplex="full" if link == "up" else None, link_raw=None, tx_good=tg, tx_bad=tb, rx_good=rg, rx_bad=rb)


def rec(data, rid):
    return {"id": rid, "kind": "switch", "ts_ms": data["observed_ms"], "data": data}


# --- common -------------------------------------------------------------------------

def test_parse_count_is_exact_and_refuses_ambiguity():
    assert parse_count("1,234,567") == 1234567
    assert parse_count("1 234 567") == 1234567
    assert parse_count("0") == 0
    assert parse_count(42) == 42
    for bad in ("12.5", "-3", "1,23", "abc", "", None, True, 2 ** 64):
        assert parse_count(bad) is None


def test_parse_duration_forms():
    assert parse_duration("3 days 4 hours 5 minutes 6 seconds") == 3 * 86400 + 4 * 3600 + 5 * 60 + 6
    assert parse_duration("1 day, 02:03:04") == 86400 + 7384
    assert parse_duration("76:12:05") == 76 * 3600 + 12 * 60 + 5
    assert parse_duration("3d 4h 5m 6s") == 273906
    assert parse_duration("93784") == 93784
    assert parse_duration("unknown") is None


def test_local_datetime_is_site_time():
    # Europe/Sarajevo is UTC+1 in December
    assert parse_local_datetime("2026-12-20 14:03:11") == parse_local_datetime("2026-12-20T13:03:11Z")
    assert parse_local_datetime("20.12.2026 14:03") == parse_local_datetime("2026-12-20 14:03:00")
    assert parse_local_datetime("not a time") is None


def test_redaction_keeps_times_and_counts():
    text = redact("12:05:33 up 192.168.1.5 8.8.8.8 fe80::1%3 2001:db8::5 00:11:22:AA:bb:cc "
                  "SN: 48575443ABCD1234 count 123456789012 password=abc me@example.com")
    for secret in ("192.168.1.5", "8.8.8.8", "2001:db8::5", "00:11:22", "48575443ABCD1234", "abc ", "example.com"):
        assert secret not in text
    assert "12:05:33" in text and "123456789012" in text
    assert "[private IPv4]" in text and "[public IPv4]" in text
    assert ip_class("100.70.1.2") == "cgnat"
    assert len(sanitize_note("x" * 1000)) == 240


def test_fmt_ratio_exact():
    assert fmt_ratio(3, 1204331) == "3 / 1,204,334 (0.0002%)"
    assert fmt_ratio(5, 95) == "5 / 100 (5%)"
    assert fmt_ratio(0, 0) == "0 / 0"
    assert fmt_ratio(None, 5) == "—"


# --- hardware facts -------------------------------------------------------------------

def test_port_plan_matches_site_and_order():
    plan = hardware.port_plan()
    assert [p["port"] for p in plan] == [1, 2, 3, 4, 5]
    assert plan[0]["peer"] == "Huawei HG8247U LAN2" and plan[0]["length_m"] == 25.0 and plan[0]["cable"] == "CAT6 S/FTP"
    assert plan[1]["role"] == "POS" and plan[1]["length_m"] == 0.5
    assert plan[2]["role"] == "Monitoring" and "Surface dock" in plan[2]["peer"] and plan[2]["length_m"] == 0.5
    assert plan[3]["role"] == plan[4]["role"] == "Spare"
    assert all(p["status"] == "planned" for p in plan)
    over = hardware.port_plan({"switch_plan": [{"port": 4, "role": "Printer", "status": "verified"}, {"port": 9}]})
    assert over[3]["role"] == "Printer" and over[3]["status"] == "verified"
    linked = hardware.port_plan({"confirmed_links": ["lan2", "sw_dock", "air"]})
    assert [p["status"] for p in linked] == ["confirmed", "planned", "confirmed", "planned", "planned"]


def test_capabilities_do_not_assume_automatic_access():
    caps = {name: status for name, status, _ in hardware.CAPABILITIES}
    assert caps["Automated readout (SNMP, syslog, API, CLI)"] == "not verified"
    assert caps["Separate CRC / FCS counter"] == "not documented"
    assert caps["Byte counters / bandwidth"] == "not documented"
    assert not any(status == "unavailable" for _, status, _ in hardware.CAPABILITIES)
    assert caps["Cable diagnostics"] == "maintenance only"
    assert all(s["url"].startswith("https://www.tp-link.com/ae/") for s in hardware.SOURCES.values())


# --- switch parsing -------------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("Link Down", ("down", None, None)), ("LinkDown", ("down", None, None)),
    ("1000M Full", ("up", 1000, "full")), ("1000MF", ("up", 1000, "full")), ("100MH", ("up", 100, "half")),
    ("10M Half", ("up", 10, "half")), ("Link Up", ("up", None, None)), ("", (None, None, None)), ("???", (None, None, None)),
])
def test_parse_link(text, expected):
    assert sw.parse_link(text) == expected


def test_parse_table_browser_copy():
    res = sw.parse_table(PASTE)
    assert [r.port for r in res.readings] == [1, 2, 3, 4, 5]
    p1 = res.readings[0]
    assert (p1.admin, p1.link, p1.speed_mbps, p1.duplex) == ("enabled", "up", 1000, "full")
    assert (p1.tx_good, p1.tx_bad, p1.rx_good, p1.rx_bad) == (1204331, 0, 998120, 3)
    assert res.readings[3].admin == "disabled" and res.readings[3].link == "down"
    assert res.warnings == []


def test_parse_table_cells_on_separate_lines_and_ocr():
    res = sw.parse_table("port 1\nEnable\n1000M Full\n12\n0\n13\n1\nport 2\nEnable\nLink Down\n0\n0\n0\n0")
    assert [(r.port, r.tx_good, r.rx_bad) for r in res.readings] == [(1, 12, 1), (2, 0, 0)]
    ocr_res = sw.parse_table("port l\tEnable\t1 OOOM Fun\t1O2\t0\t33\t0\nport 6 Enable Link Down 0 0 0 0", ocr=True)
    assert ocr_res.readings[0].port == 1 and ocr_res.readings[0].speed_mbps == 1000 and ocr_res.readings[0].tx_good == 102
    assert any("port 6" in w for w in ocr_res.warnings)


def test_parse_table_never_guesses_counters():
    res = sw.parse_table("port 1\tEnable\t1000M Full\t12\t0\t13")
    assert res.readings[0].tx_good is None and res.readings[0].rx_bad is None
    assert any("expected 4 counters" in w for w in res.warnings)
    dup = sw.parse_table("port 1\tEnable\tLink Down\t0\t0\t0\t0\nport 1\tEnable\tLink Down\t5\t5\t5\t5")
    assert len(dup.readings) == 1 and dup.readings[0].tx_good == 0
    assert not sw.parse_table("hello world").readings


def test_parse_csv_groups_snapshots_and_events():
    text = ("Observed,Port,Status,Link Status,TxGoodPkt,TxBadPkt,RxGoodPkt,RxBadPkt,Event\n"
            "2026-12-20 10:00:00,1,Enable,1000M Full,100,0,90,0,\n"
            "2026-12-20 10:00:00,2,Enable,Link Down,0,0,0,0,\n"
            "2026-12-20 12:00:00,1,Enable,1000M Full,5,0,4,0,clear\n"
            "2026-12-20 12:00:00,2,Enable,100M Full,1.5,0,0,0,\n"
            "2026-12-20 12:00:00,7,Enable,Link Down,0,0,0,0,\n")
    results, warnings = sw.parse_csv(text)
    assert len(results) == 2
    assert results[0].observed_ms < results[1].observed_ms
    assert results[1].event == "clear"
    assert results[1].readings[1].tx_good is None          # 1.5 is not an exact counter
    assert any("not an exact" in w for w in warnings) and any("port '7'" in w for w in warnings)
    assert sw.parse_csv("a,b\n1,2")[0] == []


def test_parse_cable_test():
    rows, warnings = sw.parse_cable_test("port 1\tNormal\t25\nport 2\tOpen\t3\nport 3\t---\t---\n"
                                         "port 4 Close (or Short) 1.5\nport 5 Crosstalk 12")
    assert [(r["port"], r["result"], r["distance_m"]) for r in rows] == [
        (1, "normal", 25.0), (2, "open", 3.0), (4, "short", 1.5), (5, "crosstalk", 12.0)]
    assert not warnings


# --- records and comparison -----------------------------------------------------------

def test_build_record_error_delta_and_validation():
    a = sw.build_record([reading(1, tg=100, tb=1, rg=90, rb=2)], T0, "paste")
    assert a["ports"][0]["error_delta"] is None and a["schema"] == "vera.switch.v1"
    b = sw.build_record([reading(1, tg=150, tb=4, rg=120, rb=2)], T0 + H, "manual", previous=a, previous_id="x")
    p = b["ports"][0]
    assert p["error_delta"] == 3 and p["delta"] == {"tx_good": 50, "tx_bad": 3, "rx_good": 30, "rx_bad": 0}
    assert b["prev_ms"] == T0 and b["prev_id"] == "x"
    text = json.dumps(b, allow_nan=False)
    assert len(text) < 4096
    with pytest.raises(ValueError):
        sw.build_record([{"port": 6}], T0, "paste")
    with pytest.raises(ValueError):
        sw.build_record([{"port": 1, "tx_good": -1}], T0, "paste")
    with pytest.raises(ValueError):
        sw.build_record([reading(1)], T0, "snmp")


def test_compare_operator_clear_is_not_a_delta():
    a = sw.build_record([reading(1, tg=100, tb=1, rg=90, rb=2)], T0, "paste")
    b = sw.build_record([reading(1, tg=10, tb=0, rg=9, rb=1)], T0 + H, "paste", event="clear")
    c = sw.compare(a, b)
    assert c["discontinuity"] == "operator_clear"
    entry = c["ports"][0]["counters"]["rx_bad"]
    assert entry["status"] == "reset" and entry["delta"] is None and entry["since_reset"] == 1
    assert c["ports"][0]["error_delta"] is None


def test_compare_unexplained_decreases():
    a = sw.build_record([reading(1, tg=100, tb=1, rg=90, rb=2), reading(2, tg=50, rg=40)], T0, "paste")
    all_down = sw.build_record([reading(1, tg=3, tb=0, rg=2, rb=0), reading(2, tg=1, rg=1)], T0 + H, "paste")
    assert sw.compare(a, all_down)["discontinuity"] == "all_decreased"
    partial = sw.build_record([reading(1, tg=5, tb=1, rg=95, rb=2), reading(2, tg=60, rg=45)], T0 + H, "paste")
    c = sw.compare(a, partial)
    assert c["discontinuity"] == "partial_decrease"
    assert c["ports"][0]["counters"]["tx_good"]["status"] == "decreased"
    assert c["ports"][1]["counters"]["tx_good"]["delta"] == 10
    assert "not documented" in c["discontinuity_text"]


def test_compare_reboot_between_and_missing_ports_and_link_changes():
    a = sw.build_record([reading(1, tg=100), reading(2, tg=50)], T0, "paste")
    reboot_note = {"observed_ms": T0 + 30 * MIN, "event": "reboot", "ports": []}
    b = sw.build_record([reading(1, tg=10), reading(3, link="down")], T0 + H, "paste")
    c = sw.compare(b, a, [reboot_note])                     # order is normalised
    assert c["discontinuity"] == "operator_reboot" and c["elapsed_ms"] == H
    rows = {r["port"]: r for r in c["ports"]}
    assert rows[2]["counters"]["tx_good"]["status"] == "missing"
    assert any("missing" in n for n in rows[3]["notes"])
    d = sw.build_record([reading(1, link="down", tg=100), reading(2, speed=100, tg=60)], T0 + H, "paste")
    c2 = sw.compare(a, d)
    r = {x["port"]: x for x in c2["ports"]}
    assert r[1]["link_changed"] and r[1]["link_a"] == "up" and r[1]["link_b"] == "down"
    assert any(n.startswith("Negotiated 1000M Full → 100M Full") for n in r[2]["notes"])


def test_analyze_history_and_events():
    s0 = sw.build_record([reading(1, tg=100, rb=0), reading(2, tg=10)], T0, "paste")
    s1 = sw.build_record([reading(1, tg=200, rb=4), reading(2, link="down", tg=12)], T0 + H, "ocr", previous=s0)
    cab = sw.build_record([], T0 + 90 * MIN, "paste", event="cable_test", cable_test=[{"port": 1, "result": "normal", "distance_m": 25}])
    s2 = sw.build_record([reading(1, tg=5, rb=0), reading(2, tg=1)], T0 + 2 * H, "manual", event="reboot", previous=s1)
    recs = [rec(s2, "c"), rec(cab, "k"), rec(s1, "b"), rec(s0, "a")]
    a = sw.analyze(recs)
    assert [r["id"] for r in a["snapshots"]] == ["a", "b", "c"]
    kinds = [(e["kind"], e.get("port")) for e in a["events"]]
    assert ("link", 2) in kinds and ("errors", 1) in kinds and ("discontinuity", None) in kinds
    assert ("cable_test", None) in kinds and ("reboot", None) in kinds
    hist = sw.port_history(a, 1)
    assert [h["observed_ms"] for h in hist] == [T0 + 2 * H, T0 + H, T0]
    assert hist[1]["compare"]["error_delta"] == 4 and hist[0]["discontinuity"] == "operator_reboot"
    assert a["latest"][2]["reading"]["tx_good"] == 1
    assert sw.previous_snapshot(recs, T0 + 100 * MIN)["id"] == "b"


def test_csv_round_trip():
    s0 = sw.build_record([reading(1, tg=1234567, tb=1, rg=7654321, rb=2), reading(2, link="down")], T0, "paste")
    results, warnings = sw.parse_csv(sw.to_csv([rec(s0, "a")]))
    assert not warnings and len(results) == 1
    r = results[0].readings[0]
    assert (r.tx_good, r.tx_bad, r.rx_good, r.rx_bad, r.speed_mbps) == (1234567, 1, 7654321, 2, 1000)
    assert results[0].observed_ms == T0


# --- router -----------------------------------------------------------------------------

ROUTER_TEXT = """Optical Information
Optical Signal Status: Normal
Tx Optical Power: 2.31 dBm
Rx Optical Power: -19.20 dBm
Rx Reference Value: -27 to -8 dBm
Working Voltage: 3280 mV
Bias Current: 12 mA
Working Temperature: 45 C
Device Information
SN: 48575443ABCD1234
MAC Address: 00:11:22:33:44:55
LOID: secretloid
ONT Registration Status: Registration and authentication succeeded (O5)
System Run Time: 3 days 4 hours 5 minutes 6 seconds
CPU Usage: 12%
Memory Usage: 147%
WAN Information
Status: Connected
IP Address: 100.70.1.2
Online Duration: 1 day, 02:03:04
Primary DNS: 1.1.1.1
PPPoE User Name\tsomeone
LAN2  Up  1000M  Full
LAN1  Down
LOS: Off
Alarm: None
Something else entirely
"""


def test_router_parse_and_redaction():
    res = rt.parse_readings(ROUTER_TEXT)
    v = res["values"]
    assert v["optical"]["rx_dbm"] == -19.2 and v["optical"]["tx_dbm"] == 2.31
    assert v["optical"]["rx_reference"] == "-27 to -8 dBm" and v["optical"]["voltage_v"] == 3.28
    assert v["pon_o_state"] == "O5" and v["los"] is False
    assert v["uptime_s"] == 273906 and v["wan_session_s"] == 93784
    assert v["wan"] == "connected" and v["wan_address"] == "cgnat"
    assert v["lan"]["2"] == {"link": "up", "speed_mbps": 1000, "duplex": "full"} and v["lan"]["1"]["link"] == "down"
    assert v["cpu_pct"] == 12 and "memory_pct" not in v               # 147 % is not a percentage
    assert "alarms" not in v
    assert {"SN", "MAC Address", "LOID", "Primary DNS", "PPPoE User Name"} <= set(res["redacted"])
    assert res["unrecognised"] >= 1
    data = rt.build_record(v, T0, "paste")
    blob = json.dumps(data, allow_nan=False)
    for secret in ("48575443", "00:11:22", "secretloid", "100.70.1.2", "1.1.1.1", "someone"):
        assert secret not in blob
    assert data["boot_ms"] == T0 - 273906 * 1000 and data["wan_since_ms"] == T0 - 93784 * 1000


def test_router_label_forms_and_template():
    v = rt.parse_readings("Rx Optical Power -21.5 dBm\nTx Optical Power\n2.0 dBm\nLOS: on")["values"]
    assert v["optical"]["rx_dbm"] == -21.5 and v["optical"]["tx_dbm"] == 2.0 and v["los"] is True
    empty = rt.parse_readings("Rx Optical Power: \nLOS: \nLAN1: \n")
    assert empty["values"] == {} and empty["unrecognised"] <= 1


def test_router_log_parse_redacts_and_bounds():
    lines = [f"2026-12-20 14:{i // 60:02d}:{i % 60:02d} [Warning] LOS alarm from 192.168.100.1 user=bob" for i in range(320)]
    res = rt.parse_log("\n".join(lines + ["no timestamp here"]))
    assert len(res["events"]) == rt.MAX_LOG_EVENTS and res["skipped"] == 1
    e = res["events"][-1]
    assert e["category"] == "optical" and e["severity"] == "warning"
    assert "192.168" not in e["text"] and "bob" not in e["text"]
    data = rt.build_record({}, T0, "log", log_events=res["events"])
    assert data["log_clock"] == "router_clock" and len(data["log_events"]) == rt.MAX_LOG_EVENTS


def test_router_events_and_latest_values():
    r1 = rt.build_record({"wan": "connected", "lan": {"2": {"link": "up", "speed_mbps": 1000}}, "uptime_s": 3600,
                          "wan_session_s": 600}, T0, "paste")
    r2 = rt.build_record({"wan": "disconnected", "lan": {"2": {"link": "down"}}, "uptime_s": 3600 + 3600,
                          "los": True}, T0 + H, "paste")
    recs = [{"id": "2", "ts_ms": T0 + H, "data": r2}, {"id": "1", "ts_ms": T0, "data": r1}]
    ev = rt.events(recs)
    titles = [e["title"] for e in ev]
    assert "Router boot (derived from uptime)" in titles and titles.count("Router boot (derived from uptime)") == 1
    assert "LAN2 up → down" in titles and "WAN disconnected (changed)" in titles and "LOS alarm reported" in titles
    lv = rt.latest_values(recs)
    assert lv["wan"]["value"] == "disconnected" and lv["lan.2"]["value"]["link"] == "down"
    with pytest.raises(ValueError):
        rt.build_record({}, T0, "tr069")


# --- correlation -------------------------------------------------------------------------

def test_correlate_bracketed_and_missing():
    s0 = sw.build_record([reading(2, tg=10, rb=0)], T0, "paste")
    s1 = sw.build_record([reading(2, link="down", tg=20, rb=5)], T0 + H, "paste")
    analysis = sw.analyze([rec(s1, "b"), rec(s0, "a")])
    router_recs = [{"id": "r", "ts_ms": T0 + H, "data": rt.build_record({"uptime_s": 1800}, T0 + H, "paste")}]
    inc = {"id": "i", "title": "POS unreachable", "start_ms": T0 + 20 * MIN, "end_ms": T0 + 40 * MIN}
    res = evidence.correlate(inc, analysis, router_recs)
    text = "\n".join(res["lines"])
    assert res["covered"] and "+5 BadPkt" in text and "link up → down" in text
    assert "inside the incident" in text                       # boot at T0+30min, derived
    late = evidence.correlate({"start_ms": T0 + 2 * H, "end_ms": None}, analysis, [])
    assert not late["covered"] and "not bracketed" in late["lines"][0]
    none = evidence.correlate(inc, sw.analyze([]), [])
    assert "missing" in none["lines"][0]
    items = evidence.timeline([rec(s1, "b"), rec(s0, "a")], router_recs)
    assert {e["plane"] for e in items} >= {"forwarding", "local", "management"}


# --- optional OCR (fake runner only; nothing is executed) ---------------------------------

def test_ocr_availability_and_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr, "_powershell", lambda: "powershell.exe")
    ok = ocr.available(lambda args, env, timeout: (0, "VERA-OCR-OK\n"))
    assert ok[0] is True
    nolang = ocr.available(lambda args, env, timeout: (3, "VERA-OCR-NO-LANGUAGE\n"))
    assert nolang[0] is False and "language" in nolang[1]

    def broken(args, env, timeout):
        raise OSError("nope")
    assert ocr.available(broken)[0] is False
    img = tmp_path / "shot.png"
    img.write_bytes(b"\x89PNG fixture")
    words = "\n".join(["W\t10\t100\t40\t12\tport", "W\t55\t100\t8\t12\t1", "W\t150\t101\t50\t12\tEnable",
                       "W\t10\t130\t40\t12\tport", "W\t55\t130\t8\t12\t2", "W\t150\t129\t50\t12\tEnable"])
    seen = {}

    def runner(args, env, timeout):
        seen.update(env)
        return 0, words
    text = ocr.recognise(img, runner)
    assert text.splitlines() == ["port 1\tEnable", "port 2\tEnable"]
    assert seen["VERA_OCR_PATH"].endswith("shot.png")
    with pytest.raises(ValueError):
        ocr.recognise(tmp_path / "notes.txt", runner)
    with pytest.raises(ValueError):
        ocr.recognise(tmp_path / "missing.png", runner)
    with pytest.raises(ValueError):
        ocr.recognise(img, lambda a, e, t: (1, ""))
