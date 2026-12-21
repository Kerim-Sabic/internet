"""Test support for report tests (no tests in this module).

FakeDB implements the board's storage contract in memory: iter_samples, samples, rollups,
records. The scenario holds known, hand-countable facts plus privacy traps (SSID/BSSID, MACs,
private addresses, e-mails, phone numbers, tokens, formula payloads, markup, nested dicts).
All identifiers here are made up.
"""
from __future__ import annotations

import bisect
import datetime as dt
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Europe/Sarajevo")
MIN = 60_000

# Traps that must never reach a sanitized export
TRAPS = [
    "CafeNet-Guest", "aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02", "00:11:22:33:44:55",
    "192.168.100.1", "192.168.100.23", "ana@example.com", "061-123-456", "hunter2", "abc123token",
    "=HYPERLINK", "evil.example", "<script>", "SN12345ABC", "user@isp.example", "Kasa 1",
    "Vera Italia", "4f1c2b3a9d8e7f6a5b4c3d2e1f0a9b8c", "{1d2e3f40-aaaa-bbbb-cccc-0123456789ab}",
    "Intel(R) Wi-Fi 6 AX201", "Ana Anić", "fe80::1234:5678:9abc:def0", "Office-PC",
]
DEVICE_POS = "4f1c2b3a9d8e7f6a5b4c3d2e1f0a9b8c"
DEVICE_PRN = "0a1b2c3d4e5f60718293a4b5c6d7e8f9"


def local_ms(y, mo, d, h=0, mi=0, s=0) -> int:
    return int(dt.datetime(y, mo, d, h, mi, s, tzinfo=ZONE).timestamp() * 1000)


def sample(t, path, kind, target, outcome="SUCCESS", latency=None, details=None, interval=30_000,
           baseline=True):
    return dict(requested_ms=t, started_ms=t, finished_ms=t + 50, elapsed_ms=50.0, delay_ms=0.0, path=path,
                kind=kind, target=target, outcome=outcome, verification="VERIFIED",
                latency_ms=latency, details=details or {}, interval_ms=interval, generation=1,
                baseline=baseline)


SUMS = ("n", "ok", "failed", "missing", "verified", "latency_sum", "latency_count", "observed_ms",
        "up_ms", "down_ms", "loss_n", "timeouts")
UNKNOWN = {"SELF_ASSIGNED_ADDRESS", "INTERFACE_UNAVAILABLE", "PERMISSION_DENIED", "PROBE_ERROR",
           "TARGET_UNVERIFIED", "MONITORING_GAP"}


def make_rollups(samples, site_field=True):
    """Independent minute aggregation per the board's rollup field list, plus the extras the
    real storage adds: outside, wifi low/high quality and last bssid, counters errors."""
    acc = {}
    for s in samples:
        m = s["started_ms"] // MIN * MIN
        k = (m, s["path"], s["kind"], s["target"])
        r = acc.get(k)
        if r is None:
            r = acc[k] = dict(minute_ms=m, path=s["path"], kind=s["kind"], target=s["target"],
                              latency_min=None, latency_max=None, **{x: 0 for x in SUMS})
            if site_field:
                r["outside"] = False
        d = s["details"]
        if site_field and d.get("site_state") == "WRONG_NETWORK":
            r["outside"] = True
        if s["kind"] == "wifi":
            q = d.get("quality")
            if q is not None:
                r["low"] = min(r.get("low") or [q, s["requested_ms"]], [q, s["requested_ms"]])
                r["high"] = max(r.get("high") or [q, s["requested_ms"]], [q, s["requested_ms"]])
            r["bssid"] = d.get("bssid")
        if s["kind"] == "counters":
            r["errors"] = r.get("errors", 0) + (d.get("rx_errors_delta") or 0) + (d.get("tx_errors_delta") or 0)
        r["n"] += 1
        r["verified"] += s["verification"] == "VERIFIED"
        if s["outcome"] in UNKNOWN:
            r["missing"] += 1
            continue
        r["observed_ms"] += s["interval_ms"]
        if s["outcome"] == "SUCCESS":
            r["ok"] += 1
            r["up_ms"] += s["interval_ms"]
            if s["latency_ms"] is not None:
                v = s["latency_ms"]
                r["latency_sum"] += v
                r["latency_count"] += 1
                r["latency_min"] = v if r["latency_min"] is None else min(r["latency_min"], v)
                r["latency_max"] = v if r["latency_max"] is None else max(r["latency_max"], v)
        else:
            r["failed"] += 1
            r["down_ms"] += s["interval_ms"]
        if s["kind"] in ("gateway", "device") and s["outcome"] in ("SUCCESS", "LATE_RESPONSE", "TIMEOUT"):
            r["loss_n"] += 1                       # storage semantics: echo attempts
            r["timeouts"] += s["outcome"] == "TIMEOUT"
    return sorted(acc.values(), key=lambda r: (r["minute_ms"], r["path"], r["kind"], r["target"]))


class FakeDB:
    def __init__(self, samples=(), records=None, rollups=None):
        self._s = sorted(samples, key=lambda s: s["started_ms"])
        self._keys = [s["started_ms"] for s in self._s]
        self._r = make_rollups(self._s) if rollups is None else rollups
        self._rk = [r["minute_ms"] for r in self._r] if isinstance(self._r, list) else None
        self._rec = records or {}
        self.calls = {"rollups": 0, "iter_samples": 0}

    def iter_samples(self, start_ms, end_ms, *, kind=None, path=None):
        self.calls["iter_samples"] += 1
        i = bisect.bisect_left(self._keys, start_ms)
        j = bisect.bisect_left(self._keys, end_ms)
        for s in self._s[i:j]:
            if (kind is None or s["kind"] == kind) and (path is None or s["path"] == path):
                yield dict(s, details=dict(s["details"]))

    def samples(self, start_ms, end_ms, *, kind=None, path=None, limit=10000):
        return list(self.iter_samples(start_ms, end_ms, kind=kind, path=path))[:limit]

    def rollups(self, start_ms, end_ms):
        self.calls["rollups"] += 1
        if callable(self._r):
            yield from self._r(start_ms, end_ms)
            return
        i = bisect.bisect_left(self._rk, start_ms)
        j = bisect.bisect_left(self._rk, end_ms)
        for r in self._r[i:j]:
            yield dict(r)

    def records(self, kind, start_ms=0, end_ms=None, limit=500):
        rows = [r for r in self._rec.get(kind, [])
                if r["ts_ms"] >= start_ms and (end_ms is None or r["ts_ms"] < end_ms)]
        rows.sort(key=lambda r: r["ts_ms"], reverse=True)
        return [dict(r, data=dict(r["data"])) for r in rows[:limit]]


DAY_START = local_ms(2026, 12, 14)          # Monday
OUT_ISP = (local_ms(2026, 12, 14, 13, 0), local_ms(2026, 12, 14, 13, 7))     # both paths, gateway OK
OUT_LOCAL = (local_ms(2026, 12, 14, 15, 0), local_ms(2026, 12, 14, 15, 4))   # Wi-Fi, gateway fails
GAP = (local_ms(2026, 12, 14, 2, 0), local_ms(2026, 12, 14, 3, 0))           # nothing recorded
STAFF_DOWN = local_ms(2026, 12, 14, 13, 3)
STAFF_GAP = local_ms(2026, 12, 14, 2, 30)
CHANGE_TS = local_ms(2026, 12, 14, 18, 0)


def scenario(hours=24, step=30_000):
    """One day, 30 s cadence, with two interruptions and one monitoring gap."""
    out = []
    end = DAY_START + hours * 3_600_000
    t = DAY_START
    k = 0
    while t < end:
        k += 1
        if GAP[0] <= t < GAP[1]:
            t += step
            continue
        for path in ("Ethernet", "Wi-Fi"):
            isp = OUT_ISP[0] <= t < OUT_ISP[1]
            loc = path == "Wi-Fi" and OUT_LOCAL[0] <= t < OUT_LOCAL[1]
            down = isp or loc
            base = 1.5 if path == "Ethernet" else 4.0
            out.append(sample(t, path, "gateway", "192.168.100.1",
                              "TIMEOUT" if loc else "SUCCESS", None if loc else base + (k % 5) * 0.1))
            for tgt in ("1.1.1.1", "8.8.8.8", "9.9.9.9:443"):
                out.append(sample(t, path, "tcp", tgt, "TIMEOUT" if down else "SUCCESS",
                                  None if down else 12.0 + base + (k % 7)))
            out.append(sample(t, path, "internet", "multi", "TIMEOUT" if down else "SUCCESS",
                              None if down else 13.0 + base))
            for tgt in ("1.1.1.1", "192.168.100.1"):
                out.append(sample(t, path, "dns", tgt, "TIMEOUT" if down else "SUCCESS",
                                  None if down else 9.0 + base,
                                  {"roles": ["cloudflare"] if tgt == "1.1.1.1" else ["gateway"],
                                   "answers": ["192.168.100.23"]}))
            out.append(sample(t, path, "device", DEVICE_POS, "TIMEOUT" if loc else "SUCCESS",
                              None if loc else 2.0, {"role": "POS", "name": "Kasa 1",
                                                     "address": "192.168.100.23"}))
            if k % 4 == 0:
                out.append(sample(t, path, "https", "1.1.1.1", "TIMEOUT" if down else "SUCCESS",
                                  None if down else 80.0 + base, {"status": 204, "url": "https://evil.example/x?token=abc123token"}))
                out.append(sample(t, path, "link", "adapter", "SUCCESS", None,
                                  {"guid": "{1d2e3f40-aaaa-bbbb-cccc-0123456789ab}", "name": "Office-PC NIC",
                                   "speed_mbps": 1000 if path == "Ethernet" else 433, "up": True}))
        if k % 10 == 0:
            out.append(sample(t, "Wi-Fi", "wifi", "radio", "SUCCESS", None, {
                "ssid": "CafeNet-Guest", "bssid": "aa:bb:cc:dd:ee:01" if t < OUT_LOCAL[0] else "aa:bb:cc:dd:ee:02",
                "rssi_dbm": -60 - (k % 9), "channel": 36 if t < OUT_LOCAL[0] else 6, "quality": 80,
                "rx_mbps": 433, "tx_mbps": 390, "nested": {"token": "abc123token"}}))
            for path in ("Ethernet", "Wi-Fi"):
                out.append(sample(t, path, "counters", "adapter", "SUCCESS", None, {
                    "rx_errors": k // 100, "tx_errors": 0, "rx_discards": 0, "tx_discards": 0,
                    "rx_errors_delta": 1 if k % 100 == 0 else 0, "tx_errors_delta": 0,
                    "speed_mbps": 1000 if path == "Ethernet" else 433, "duplex": "Full",
                    "mac": "00:11:22:33:44:55"}))
            out.append(sample(t, "System", "health", "monitor", "SUCCESS", None, {"cpu": 3}))
        t += step
    out.append(sample(OUT_LOCAL[0] + 20_000, "System", "event", "windows", "SUCCESS", None, {
        "timestamp_ms": OUT_LOCAL[0] + 20_000, "provider": "Microsoft-Windows-WLAN-AutoConfig",
        "event_id": 8003, "category": "wlan", "ssid": "CafeNet-Guest"}))
    out.append(sample(OUT_LOCAL[0] + 40_000, "System", "event", "windows", "SUCCESS", None, {
        "timestamp_ms": OUT_LOCAL[0] + 40_000, "provider": "Intel(R) Wi-Fi 6 AX201 =cmd|' /C calc'!A0",
        "event_id": 7021, "category": "=driver"}))
    return out


def records():
    return {
        "staff": [
            {"id": "s1", "kind": "staff", "ts_ms": STAFF_DOWN,
             "data": {"category": "POS froze", "note": "Ana Anić says POS froze; call 061-123-456 or ana@example.com"}},
            {"id": "s2", "kind": "staff", "ts_ms": STAFF_GAP,
             "data": {"category": "Order failed", "note": '=HYPERLINK("http://evil.example","x")'}},
        ],
        "change": [
            {"id": "c1", "kind": "change", "ts_ms": CHANGE_TS,
             "data": {"category": "Router replaced", "note": "new admin password hunter2 token=abc123token",
                      "who": {"email": "user@isp.example"}}},
        ],
        "incident": [
            {"id": "inc-1", "kind": "incident", "ts_ms": OUT_ISP[0],
             "data": {"id": "inc-1", "title": "<script>alert(1)</script> Internet down & <b>bold</b>",
                      "domain": "isp", "status": "resolved", "confidence": "high",
                      "start_ms": OUT_ISP[0], "end_ms": OUT_ISP[1], "paths": ["Ethernet", "Wi-Fi"],
                      "evidence": ["3 of 3 direct targets failed on Ethernet", {"ssid": "CafeNet-Guest"}],
                      "missing": ["WAN optical level"], "action": "Send ISP report",
                      "impact": "POS cloud orders failed for 7 min",
                      "debug": {"gateway": "192.168.100.1", "nested": [{"bssid": "aa:bb:cc:dd:ee:01"}]}}},
            {"id": "inc-2", "kind": "incident", "ts_ms": OUT_LOCAL[0],
             "data": {"id": "inc-2", "title": "Wi-Fi gateway unreachable", "domain": "Wi-Fi",
                      "status": "OPEN", "confidence": "medium", "start_ms": OUT_LOCAL[0], "end_ms": None,
                      "paths": ["Wi-Fi"], "evidence": [], "missing": [], "action": "Check access point"}},
        ],
        "switch": [
            {"id": "sw1", "kind": "switch", "ts_ms": OUT_LOCAL[0] + 60_000,
             "data": {"ports": [{"port": 3, "link": "up", "error_delta": 5,
                                 "name": "Office-PC 00:11:22:33:44:55", "extra": {"token": "abc123token"}},
                                {"port": "7; DROP", "link": "=1+1", "error_delta": "9"},
                                {"port": 4, "link": "down", "error_delta": 0}]}},
        ],
        "event": [
            {"id": "e1", "kind": "event", "ts_ms": OUT_LOCAL[0] + 20_000,
             "data": {"timestamp_ms": OUT_LOCAL[0] + 20_000, "provider": "Microsoft-Windows-WLAN-AutoConfig",
                      "event_id": 8003, "category": "wlan", "ssid": "CafeNet-Guest"}},
            {"id": "e2", "kind": "event", "ts_ms": OUT_LOCAL[0] + 40_000,
             "data": {"timestamp_ms": OUT_LOCAL[0] + 40_000,
                      "provider": "Intel(R) Wi-Fi 6 AX201 =cmd|' /C calc'!A0", "event_id": 7021,
                      "category": "=driver"}},
        ],
        "router": [
            {"id": "r1", "kind": "router", "ts_ms": OUT_ISP[0] + 60_000,
             "data": {"los": True, "wan": "down", "serial": "SN12345ABC", "pppoe_user": "user@isp.example"}},
        ],
    }


_CACHE = {}


def fake_db(hours=24) -> FakeDB:
    if hours not in _CACHE:
        _CACHE[hours] = (scenario(hours), make_rollups(scenario(hours)))
    s, r = _CACHE[hours]
    return FakeDB(s, records(), rollups=r)
