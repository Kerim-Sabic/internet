"""Time-weighted statistics, interval algebra and robust baseline (offline, deterministic)."""
from __future__ import annotations

import random

from app.analysis import (RobustBaseline, merge_intervals, statistics, subtract_intervals,
                          weighted_percentile)
from tests.test_analysis_helpers import T0, sample


def series(outcomes, step=1000, start=T0, **kw):
    return [sample(start + i * step, "Ethernet", "gateway", "10.20.0.1", oc, interval=step,
                   verification="PARTIALLY_VERIFIED", latency=float(i % 10 + 1), **kw)
            for i, oc in enumerate(outcomes) if oc is not None]


def test_all_up_full_coverage():
    s = statistics(series(["SUCCESS"] * 60), T0, T0 + 60_000)
    assert s["availability"] == 100.0 and s["coverage"] == 100.0 and s["loss"] == 0.0
    assert s["unknown_ms"] == 0 and s["downtime_ms"] == 0 and s["samples"] == 60


def test_downtime_and_loss_time_weighted():
    s = statistics(series(["SUCCESS"] * 30 + ["TIMEOUT"] * 10 + ["SUCCESS"] * 20), T0, T0 + 60_000)
    assert s["downtime_ms"] == 10_000 and s["loss"] == round(1000 / 60, 4)
    assert s["availability"] == round(100 * 50 / 60, 4)
    assert s["outages"] == 1 and s["longest_outage_ms"] == 10_000 and s["micro"] == 0


def test_missing_samples_are_unknown_not_down():
    outs = ["SUCCESS"] * 20 + [None] * 20 + ["SUCCESS"] * 20
    s = statistics(series(outs), T0, T0 + 60_000)
    assert s["unknown_ms"] == 20_000 and s["downtime_ms"] == 0
    assert s["availability"] == 100.0 and round(s["coverage"], 2) == round(100 * 40 / 60, 2)


def test_unknown_outcomes_and_no_baseline_are_excluded():
    rows = series(["SUCCESS"] * 10 + ["PROBE_ERROR"] * 10 + ["TARGET_UNVERIFIED"] * 10)
    rows += series(["TIMEOUT"] * 10, start=T0 + 30_000, baseline=False)
    s = statistics(rows, T0, T0 + 40_000)
    assert s["downtime_ms"] == 0 and s["known_ms"] == 10_000 and s["availability"] == 100.0
    assert s["loss"] == 0.0 and s["unknown"] == 30


def test_wrong_network_rows_are_unknown():
    rows = series(["TIMEOUT"] * 10, site_state="WRONG_NETWORK")
    s = statistics(rows, T0, T0 + 10_000)
    assert s["availability"] is None and s["coverage"] == 0.0 and s["downtime_ms"] == 0


def test_gap_rows_cut_coverage():
    rows = series(["SUCCESS"] * 60)
    rows.append(sample(T0 + 30_000, "System", "gap", "monitor", "MONITORING_GAP", latency=None,
                       verification="UNVERIFIED", start_ms=T0 + 20_000, end_ms=T0 + 30_000))
    s = statistics(rows, T0, T0 + 60_000)
    assert s["unknown_ms"] == 10_000 and s["gap_ms"] == 10_000


def test_window_clipping_and_empty():
    s = statistics(series(["SUCCESS"] * 60), T0 + 10_500, T0 + 20_500)
    assert s["known_ms"] == 10_000 and s["coverage"] == 100.0
    e = statistics([], T0, T0 + 1000)
    assert e["availability"] is None and e["coverage"] == 0.0 and e["p50"] is None


def test_late_response_is_degraded_but_available():
    s = statistics(series(["SUCCESS"] * 5 + ["LATE_RESPONSE"] * 5), T0, T0 + 10_000)
    assert s["degraded_ms"] == 5000 and s["availability"] == 100.0 and s["late"] == 5


def test_degraded_threshold_by_latency():
    s = statistics(series(["SUCCESS"] * 10), T0, T0 + 10_000, degraded_above_ms=5)
    assert s["degraded_ms"] == 5000


def test_percentiles_and_jitter():
    s = statistics(series(["SUCCESS"] * 100), T0, T0 + 100_000)
    assert s["p50"] == 5.0 and s["p95"] == 10.0 and s["p99"] == 10.0
    assert s["min"] == 1.0 and s["max"] == 10.0 and s["jitter"] is not None


def test_micro_outages_and_merge():
    outs = (["SUCCESS"] * 10 + ["TIMEOUT"] * 2 + ["SUCCESS"] * 2 + ["TIMEOUT"] * 2 + ["SUCCESS"] * 10)
    s = statistics(series(outs), T0, T0 + 26_000)
    assert s["outages"] == 2 and s["micro"] == 2
    merged = statistics(series(outs), T0, T0 + 26_000, merge_ms=3000)
    assert merged["outages"] == 1 and merged["longest_outage_ms"] == 6000


def test_irregular_interval_with_jitter_is_contiguous():
    rows = [sample(T0 + i * 1000 + (137 if i % 2 else 0), "Ethernet", "gateway", "g", "SUCCESS",
                   verification="PARTIALLY_VERIFIED") for i in range(30)]
    s = statistics(rows, T0, T0 + 30_000)
    assert s["coverage"] > 99


def test_mixed_series_is_flagged():
    rows = series(["SUCCESS"] * 5) + [sample(T0, "Wi-Fi", "gateway", "g", "SUCCESS",
                                             verification="PARTIALLY_VERIFIED")]
    assert statistics(rows, T0, T0 + 5000)["mixed"] is True


def test_interval_algebra():
    assert merge_intervals([(5, 10), (0, 3), (3, 4), (9, 12)]) == [(0, 4), (5, 12)]
    assert merge_intervals([(0, 3), (5, 8)], gap_ms=2) == [(0, 8)]
    assert subtract_intervals([(0, 10)], [(2, 3), (5, 7)]) == [(0, 2), (3, 5), (7, 10)]
    assert subtract_intervals([(0, 10)], [(0, 10)]) == []


def test_weighted_percentile():
    assert weighted_percentile([(1, 1), (2, 1), (3, 1), (4, 1)], 50) == 2
    assert weighted_percentile([(1, 1), (100, 9)], 50) == 100
    assert weighted_percentile([], 50) is None


def test_baseline_detects_step_and_resists_outliers():
    rng = random.Random(7)
    b = RobustBaseline()
    for i in range(200):
        r = b.update(10 + rng.uniform(-0.5, 0.5), i)
        assert not r["shift"]
    for i in range(200, 260):
        b.update(500.0 if i % 15 == 0 else 10 + rng.uniform(-0.5, 0.5), i)
        assert not b.shift, "isolated spikes are winsorized and do not alarm"
    assert 9 < b.level < 11.5
    started = None
    for i in range(260, 320):
        if b.update(40 + rng.uniform(-0.5, 0.5), i)["started"]:
            started = i
            break
    assert started is not None and started - 260 < 15


def test_baseline_relearns_persistent_step():
    b = RobustBaseline()
    b.relearn = 50
    for i in range(100):
        b.update(10.0, i)
    for i in range(100, 200):
        b.update(40.0, i)
    for i in range(200, 260):
        b.update(40.0, i)
    assert not b.shift and abs(b.level - 40.0) < 1
