"""app.reliability: interval-weighted statistics from rollups (offline, deterministic)."""
from __future__ import annotations

import datetime as dt
import json
import os
import random
from pathlib import Path

import pytest

from app import reliability as rel
from app.model import Sample
from app.storage import Database, merge_rollups
from app.timeutil import DAY, MINUTE, ZONE

HOUR = 3_600_000
# Monday 2026-10-19 00:00 Sarajevo (UTC+2) -> 2026-10-18 22:00 UTC
MONDAY = int(dt.datetime(2026, 10, 19, tzinfo=ZONE).timestamp() * 1000)
SRC = {"Ethernet": ("192.0.2.3", 1), "Wi-Fi": ("192.0.2.4", 2)}


# ----------------------------------------------------------------- fixture builder
def sample(t, path, kind, target, ok=True, latency=10.0, interval=2000, verified=True,
           details=None, outcome=None):
    src, idx = SRC[path]
    d = {"source": src, "index": idx, "site_state": "PARTIALLY_VERIFIED", **(details or {})}
    out = outcome or ("SUCCESS" if ok else "TIMEOUT")
    return Sample(t, t, t + 5, 5.0, 0.0, path, kind, target, out,
                  "VERIFIED" if verified else "PARTIALLY_VERIFIED",
                  latency if out == "SUCCESS" else None, d, interval, 1, True).to_dict()


def minute_rows(t, path, *, down=0, gw_loss=0, outside=False, latency=10.0, bssid=None,
                quality=80, rand=None, dns_fail=0, link_down=False):
    """One minute of one path. down = seconds of failed internet at the end of the minute."""
    rows = []
    extra = {"site_state": "WRONG_NETWORK"} if outside else {}
    for s in range(0, 60, 2):
        bad = s >= 60 - down
        lat = latency + (rand.uniform(-2, 2) if rand else 0)
        rows.append(sample(t + s * 1000, path, "internet", "multi", not bad, lat, 2000, details=extra))
    for s in range(60):
        rows.append(sample(t + s * 1000, path, "gateway", "192.0.2.1", s >= gw_loss, 2.0, 1000,
                           verified=False))
        rows.append(sample(t + s * 1000, path, "link", path, not link_down, None, 1000,
                           verified=False, outcome="SUCCESS" if not link_down else "INTERFACE_UNAVAILABLE"))
    for s in range(0, 60, 5):
        for k, res in enumerate(("192.0.2.1", "192.0.2.21")):
            rows.append(sample(t + s * 1000 + 100 + k, path, "dns", res, not (s < dns_fail * 5), 8.0, 5000,
                               details=extra))
        if path == "Wi-Fi":
            rows.append(sample(t + s * 1000 + 200, path, "wifi", "association", True, None, 5000,
                               verified=False, details={"bssid": bssid or "ap-one", "quality": quality}))
    rows.sort(key=lambda r: r["requested_ms"])
    return rows


def build(tmp, minutes, plan=lambda i, path: {}, start=MONDAY, paths=("Ethernet", "Wi-Fi"),
          skip=()):
    db = Database(Path(tmp) / "fixture.db").initialize()
    with db.transaction() as conn:
        for i in range(minutes):
            if i in skip:
                continue
            t = start + i * MINUTE
            rows = []
            for p in paths:
                rows += minute_rows(t, p, **plan(i, p))
            rows.sort(key=lambda r: r["requested_ms"])
            db.put_minute(conn, t, rows)
    return db


def series(result, path, kind, target=None):
    return next(s for s in result["series"] if s["path"] == path and s["kind"] == kind
                and (target is None or s["target"] == target))


# ----------------------------------------------------------------- pure helpers
def test_quantile_robust_histogram():
    assert rel.quantile([], .5) is None
    assert rel.quantile([5], .99) == 5.0
    assert rel.quantile([1, 2, 3, 4], .5) == 2.5
    assert rel.quantile(list(range(101)), .95) == 95.0
    assert rel.robust([1, 2, 3, 100]) == (2.5, 1.0)
    h = rel.histogram([5_000, 30_000, 120_000, 600_000, 1_800_000, 2 * HOUR])
    assert [b["count"] for b in h] == [1, 1, 1, 1, 1, 1]


def test_periods_follow_trading_hours():
    assert rel.periods(12, 21) == [("Overnight", 0, 6), ("Before opening", 6, 12), ("Lunch", 12, 15),
                                   ("Afternoon", 15, 18), ("Evening", 18, 21), ("After closing", 21, 24)]
    p = rel.periods(8, 23)
    assert ("Lunch", 8, 15) in p and ("After closing", 23, 24) in p
    hours = [h for _, a, b in p for h in range(a, b)]
    assert sorted(hours) == list(range(24))               # covers the day exactly once
    assert rel.periods(22, 3) == rel.periods(12, 21)      # invalid -> default


# ----------------------------------------------------------------- interval-weighted figures
def test_downtime_interruptions_micro_and_coverage(tmp_path):
    def plan(i, path):
        if path == "Ethernet" and 30 <= i < 35:
            return {"down": 60}
        if path == "Ethernet" and i == 70:
            return {"down": 20}
        return {}
    db = build(tmp_path, 120, plan)
    r = rel.analyze(db, MONDAY, MONDAY + 2 * HOUR, {})
    e = series(r, "Ethernet", "internet")
    assert e["down_ms"] == 5 * MINUTE + 20_000
    assert e["observed_ms"] == 2 * HOUR and e["coverage"] == 100.0
    assert e["availability"] == pytest.approx(100 * (1 - 320_000 / (2 * HOUR)), abs=1e-3)
    assert e["interruptions"] == 2 and e["micro"] == 1 and e["longest_ms"] == 5 * MINUTE
    assert e["longest_start_ms"] == MONDAY + 30 * MINUTE
    assert e["mttr_ms"] == pytest.approx(160_000)
    assert e["mtbi_ms"] == pytest.approx(e["up_ms"] / 2)
    w = series(r, "Wi-Fi", "internet")
    assert w["availability"] == 100.0 and w["interruptions"] == 0 and w["mtbi_ms"] is None
    json.dumps(r)


def test_missing_minutes_are_unknown_not_down_and_split_runs(tmp_path):
    def plan(i, path):
        return {"down": 60} if path == "Ethernet" and i in (10, 12) else {}
    db = build(tmp_path, 60, plan, skip={11, 40, 41})
    r = rel.analyze(db, MONDAY, MONDAY + HOUR, {})
    e = series(r, "Ethernet", "internet")
    assert e["unknown_ms"] == 3 * MINUTE and e["down_ms"] == 2 * MINUTE
    assert e["coverage"] == pytest.approx(100 * 57 / 60, abs=1e-3)
    assert e["interruptions"] == 2                           # a gap never joins two failures


def test_wrong_network_excluded_from_internet_only(tmp_path):
    def plan(i, path):
        return {"outside": True, "down": 60} if i < 20 else {}
    db = build(tmp_path, 60, plan, paths=("Ethernet",))
    r = rel.analyze(db, MONDAY, MONDAY + HOUR, {})
    e = series(r, "Ethernet", "internet")
    assert e["down_ms"] == 0 and e["observed_ms"] == 40 * MINUTE and e["outside_ms"] > 0
    g = series(r, "Ethernet", "gateway")
    assert g["observed_ms"] == HOUR                          # local check still counted
    assert r["outside_rows_excluded"] > 0
    assert {"code": "outside", "count": r["outside_rows_excluded"]} in r["notes"]


def test_gateway_loss_dns_and_conditional_failure(tmp_path):
    def plan(i, path):
        if path != "Ethernet":
            return {}
        if i < 10:
            return {"gw_loss": 6, "down": 60}               # 10% loss, internet down too
        if i < 20:
            return {"gw_loss": 6}
        if i < 30:
            return {"dns_fail": 6}                          # half of DNS queries fail
        return {}
    db = build(tmp_path, 60, plan)
    r = rel.analyze(db, MONDAY, MONDAY + HOUR, {})
    g = series(r, "Ethernet", "gateway")
    assert g["loss"] == pytest.approx(100 * 120 / 3600, abs=1e-3)
    assert r["paths"]["Ethernet"]["gateway_loss"] == pytest.approx(g["loss"], abs=1e-3)
    c = r["conditional"]["Ethernet"]
    assert c["gateway_loss_minutes"] == 20 and c["down_rate_given_gateway_loss"] == 50.0
    assert c["down_rate"] == pytest.approx(100 * 10 / 60, abs=1e-3)
    d = series(r, "Ethernet", "dns", "192.0.2.1")
    assert d["failed"] == 60 and d["interruptions"] == 1
    assert r["paths"]["Ethernet"]["dns_success"] == pytest.approx(100 * (1 - 120 / 1440), abs=1e-3)


def test_degraded_minutes_use_robust_threshold(tmp_path):
    def plan(i, path):
        return {"latency": 80.0} if path == "Ethernet" and 40 <= i < 45 else {}
    db = build(tmp_path, 60, plan)
    e = series(rel.analyze(db, MONDAY, MONDAY + HOUR, {}), "Ethernet", "internet")
    assert e["degraded_ms"] == 5 * MINUTE and e["degraded_threshold_ms"] < 80
    assert e["p50"] == pytest.approx(10.0) and e["p99"] > 10


# ----------------------------------------------------------------- local calendar
def test_heatmap_and_daily_use_sarajevo_time_across_dst(tmp_path):
    # 2026-10-25 is the Sunday the clocks go back: that local day has 25 hours.
    sunday = int(dt.datetime(2026, 10, 25, tzinfo=ZONE).timestamp() * 1000)
    monday = int(dt.datetime(2026, 10, 26, tzinfo=ZONE).timestamp() * 1000)
    assert monday - sunday == 25 * HOUR
    hours = rel._Hours()
    cells, days, hod = rel.calendar(sunday, monday, hours)
    assert days == {"2026-10-25": 25 * HOUR}
    assert cells[(6, 2)] == 2 * HOUR                       # 02:00-03:00 happened twice
    assert sum(cells.values()) == 25 * HOUR

    def plan(i, path):
        return {"down": 60} if path == "Ethernet" and i == 13 * 60 + 5 else {}   # 13:05 local Monday
    db = build(tmp_path, 14 * 60, plan, start=MONDAY)
    r = rel.analyze(db, MONDAY, MONDAY + 14 * 60 * MINUTE, {})
    cell = r["heat"]["Ethernet internet"][0][13]
    assert cell["down_ms"] == MINUTE and cell["coverage"] == 100.0
    assert r["heat"]["Ethernet internet"][0][12]["value"] == 100.0
    assert r["heat"]["Ethernet internet"][1][13]["value"] is None          # Tuesday unobserved
    assert r["daily"][0]["day"] == "2026-10-19"
    lunch = next(p for p in r["periods"] if p["name"] == "Lunch")
    assert lunch["trading"] and lunch["Ethernet"]["down_ms"] == MINUTE
    assert r["trading_split"]["inside"]["Ethernet"]["down_ms"] == MINUTE
    assert r["trading_split"]["outside"]["Ethernet"]["down_ms"] == 0
    assert r["trading_split"]["inside"]["span_ms"] == 2 * HOUR            # 12:00-14:00 observed range


def test_custom_trading_hours(tmp_path):
    db = build(tmp_path, 30, start=MONDAY + 9 * HOUR)
    r = rel.analyze(db, MONDAY + 9 * HOUR, MONDAY + 9 * HOUR + 30 * MINUTE,
                    {"trading_start": 8, "trading_end": 23})
    assert r["trading"] == {"start": 8, "end": 23}
    assert r["trading_split"]["inside"]["Ethernet"]["coverage"] == 100.0
    assert "Ethernet" not in r["trading_split"]["outside"]


# ----------------------------------------------------------------- baselines
def test_baseline_flags_worse_than_usual_and_insufficient(tmp_path):
    rand = random.Random(7)
    start = MONDAY
    total = 3 * 24 * 60 + 60

    def plan(i, path):
        if path != "Ethernet":
            return {}
        if i >= total - 30:
            return {"latency": 40.0, "rand": rand}
        return {"latency": 10.0, "rand": rand}
    db = build(tmp_path, total, plan, start=start, paths=("Ethernet",))
    end = start + total * MINUTE
    r = rel.analyze(db, start, end, {}, raw=False, evidence=False)
    rows = {(b["series"], b["window"]): b for b in r["baselines"]}
    hit = rows[("Ethernet Internet latency", "30 min")]
    assert hit["indicator"] == "Worse than usual" and hit["z"] > 3
    assert hit["n_baseline"] >= 60 and hit["current"] == pytest.approx(40, abs=2.5)
    calm = rows[("Ethernet Gateway latency", "30 min")]
    assert calm["indicator"] == "Within usual range"
    assert rows[("Ethernet Internet availability", "30 min")]["indicator"] == "Within usual range"
    assert ("Ethernet Internet latency", "7 days") not in rows                  # longer than range
    assert rows[("Ethernet Internet latency", "24 h")]["n_baseline"] >= 1400
    assert hit["ewma"] > 30                                                     # recent level
    # one day only: the 6 h window has no earlier day -> insufficient
    short = rel.analyze(db, end - 8 * HOUR, end, {}, raw=False, evidence=False)
    six = {(b["series"], b["window"]): b for b in short["baselines"]}[("Ethernet Internet latency", "6 h")]
    assert six["indicator"] == "Insufficient data"


# ----------------------------------------------------------------- raw subset and dual path
def test_raw_subset_exact_percentiles_jitter_and_roams():
    rows = [sample(MONDAY + i * 1000, "Ethernet", "gateway", "gw", True, v, 1000, verified=False)
            for i, v in enumerate((10.0, 12.0, 11.0, 15.0))]
    rows += [sample(MONDAY + 10_000 + i * 5000, "Wi-Fi", "wifi", "association", True, None, 5000,
                    verified=False, details={"bssid": b, "quality": q})
             for i, (b, q) in enumerate((("ap-a", 70), ("ap-a", 72), ("ap-b", 40), ("ap-a", 90)))]
    rows += [sample(MONDAY + 30_000, "Ethernet", "internet", "multi", True, 999.0,
                    details={"site_state": "WRONG_NETWORK"})]
    out = rel.raw_subset(rows, MONDAY, MONDAY + HOUR)
    g = next(s for s in out["series"] if s["kind"] == "gateway")
    assert g["jitter_ms"] == pytest.approx((2 + 1 + 4) / 3, abs=1e-3)
    assert g["p50"] == 11.5 and g["n"] == 4
    assert not any(s["kind"] == "internet" for s in out["series"])           # wrong network skipped
    assert out["roams"] == 2 and out["roams_per_hour"] == 2.0
    a = {x["bssid"]: x for x in out["aps"]}
    assert a["ap-a"]["samples"] == 3 and a["ap-b"]["quality_min"] == 40


def test_dual_path_correlation_requires_distinct_verified_sources(tmp_path):
    def plan(i, path):
        return {"down": 60} if 20 <= i < 23 else {}
    db = build(tmp_path, 120, plan)
    r = rel.analyze(db, MONDAY, MONDAY + 2 * HOUR, {})
    c = r["correlation"]
    assert c["status"] == "shown" and c["evidence"]["confirmed"]
    assert c["both_down_min"] == 3 and c["p_wifi_given_eth"] == 100.0
    assert c["lift"] == pytest.approx(3 / (3 * 3 / 120), abs=1e-3)
    # Same source on both paths (e.g. both bound to one adapter): never shown.
    shared = [[{**x, "details": {**x["details"], "source": "192.0.2.3", "index": 1}}
               for x in minute_rows(MONDAY, "Ethernet")[:1] + minute_rows(MONDAY, "Wi-Fi")[:1]]
              for _ in range(5)]
    ev = rel.distinct_sources(shared)
    assert ev["checked_minutes"] == 5 and not ev["confirmed"]
    assert rel.correlation(r["correlation"], ev)["status"] == "not shown"
    unverified = [[{**x, "verification": "UNVERIFIED"} for x in m] for m in
                  [minute_rows(MONDAY, "Ethernet")[:1] + minute_rows(MONDAY, "Wi-Fi")[:1]] * 4]
    assert not rel.distinct_sources(unverified)["confirmed"]


def test_single_path_has_no_correlation_and_empty_range_rejected(tmp_path):
    db = build(tmp_path, 30, paths=("Ethernet",))
    r = rel.analyze(db, MONDAY, MONDAY + 30 * MINUTE, {})
    assert r["correlation"]["status"] == "not shown"
    with pytest.raises(ValueError):
        rel.analyze(db, MONDAY, MONDAY, {})


def test_empty_database_gives_empty_but_valid_result(tmp_path):
    db = Database(tmp_path / "empty.db").initialize()
    r = rel.analyze(db, MONDAY, MONDAY + HOUR, {})
    assert r["series"] == [] and r["heat"] == {} and r["rollup_rows"] == 0
    assert r["notes"] == [{"code": "no_internet"}]
    json.dumps(r)


def test_partial_minutes_at_range_edges_are_not_guessed(tmp_path):
    db = build(tmp_path, 10)
    r = rel.analyze(db, MONDAY + 30_000, MONDAY + 5 * MINUTE + 30_000, {})
    e = series(r, "Ethernet", "internet")
    assert e["observed_ms"] <= 5 * MINUTE
    assert e["coverage"] == pytest.approx(100.0, abs=1.0)


# ----------------------------------------------------------------- 30-day synthetic database (read only)
SYNTH = Path(__file__).resolve().parents[1] / "qa" / "synthetic-30d" / "offline-only.db"


@pytest.mark.skipif(not SYNTH.exists(), reason="synthetic 30-day database not built")
def test_thirty_day_synthetic_database_read_only():
    from tools.benchmark import START
    before = SYNTH.stat().st_mtime_ns, SYNTH.stat().st_size
    db = Database(SYNTH)
    end = START + 30 * DAY
    r = rel.analyze(db, START, end, db.settings())
    # benchmark: one missing minute per day, a 5-minute external failure every fifth day
    for path in ("Ethernet", "Wi-Fi"):
        e = series(r, path, "internet")
        assert e["observed_ms"] == 30 * DAY - 30 * MINUTE
        assert e["down_ms"] == 6 * 5 * MINUTE
        assert e["interruptions"] == 6 and e["longest_ms"] == 5 * MINUTE and e["micro"] == 0
        assert e["availability"] == pytest.approx(100 * (1 - 30 * MINUTE / (30 * DAY - 30 * MINUTE)), abs=1e-3)
        assert series(r, path, "gateway")["loss"] == 0.0
    assert r["correlation"]["status"] == "shown" and r["correlation"]["both_down_min"] == 30
    assert r["rollup_rows"] == 29 * (30 * 1440 - 30)
    assert r["raw"]["samples"] > 100_000 and not r["raw"]["truncated"]
    assert len(r["daily"]) in (30, 31) and len(json.dumps(r)) < 2_000_000
    assert r["compute_ms"] < 60_000
    assert (SYNTH.stat().st_mtime_ns, SYNTH.stat().st_size) == before          # nothing written
